from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError
from moto import mock_aws

from scanner.checks import ec2_downsize
from scanner.checks.ec2_downsize import check_oversized_instances
from scanner.notify import _format_slack_payload
from scanner.pricing import ec2_monthly_cost, ec2_one_size_down
from scanner.text_report import format_text_report

REGION = "us-east-1"


def test_pricing_and_size_steps():
    assert ec2_monthly_cost("m5.xlarge") == round(0.096 * 2 * 730, 2)
    assert ec2_one_size_down("m5.xlarge") == "m5.large"
    assert ec2_one_size_down("m6g.large") == "m6g.medium"  # Graviton has .medium
    assert ec2_one_size_down("m5.large") is None  # Intel stops at .large
    assert ec2_one_size_down("x2iedn.24xlarge") is None  # not in the table
    assert ec2_monthly_cost("t3.micro") is None


class FakeComputeOptimizer:
    def __init__(self, pages=None, error=None):
        self.pages, self.error, self.calls = pages or [], error, []

    def get_ec2_instance_recommendations(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.pages[len(self.calls) - 1]


def test_compute_optimizer_recommendations_are_used_when_enabled():
    co = FakeComputeOptimizer(pages=[
        {"instanceRecommendations": [{
            "instanceArn": "arn:aws:ec2:us-east-1:123456789012:instance/i-0big",
            "currentInstanceType": "m5.2xlarge",
            "finding": "Overprovisioned",
            "recommendationOptions": [
                {"instanceType": "m5.large", "rank": 2, "savingsOpportunity": {"estimatedMonthlySavings": {"value": 200.0}}},
                {"instanceType": "m5.xlarge", "rank": 1, "savingsOpportunity": {"estimatedMonthlySavings": {"value": 140.16}}},
            ],
        }], "nextToken": "page2"},
        {"instanceRecommendations": []},
    ])

    findings = check_oversized_instances(None, None, REGION, compute_optimizer_client=co)

    assert len(co.calls) == 2 and co.calls[1]["nextToken"] == "page2"
    assert [f.resource_id for f in findings] == ["i-0big"]
    assert findings[0].metadata["suggested_type"] == "m5.xlarge"  # rank 1 wins
    assert findings[0].estimated_monthly_cost_usd == 140.16
    assert findings[0].metadata["source"] == "compute_optimizer"


def _put_cpu(cw, instance_id, values):
    now = datetime.now(timezone.utc)
    data = [{
        "MetricName": "CPUUtilization",
        "Dimensions": [{"Name": "InstanceId", "Value": instance_id}],
        "Timestamp": now - timedelta(hours=h + 1),
        "Value": v,
    } for h, v in enumerate(values)]
    for i in range(0, len(data), 500):
        cw.put_metric_data(Namespace="AWS/EC2", MetricData=data[i:i + 500])


@mock_aws
def test_cpu_fallback_when_compute_optimizer_is_off(monkeypatch):
    monkeypatch.setattr(ec2_downsize, "MIN_AGE_DAYS", 0)
    ec2, cw = boto3.client("ec2", REGION), boto3.client("cloudwatch", REGION)

    def launch(instance_type):
        return ec2.run_instances(ImageId="ami-12345678", MinCount=1, MaxCount=1,
                                 InstanceType=instance_type)["Instances"][0]["InstanceId"]

    idle = launch("m5.xlarge")
    busy = launch("m5.xlarge")
    spiky = launch("m5.xlarge")
    burstable = launch("t3.large")
    smallest = launch("m5.large")
    few_points = launch("m5.xlarge")
    hours = 14 * 24 - 2
    _put_cpu(cw, idle, [2.0] * hours)
    _put_cpu(cw, busy, [35.0] * hours)
    _put_cpu(cw, spiky, [2.0] * (hours - 1) + [80.0])
    _put_cpu(cw, burstable, [1.0] * hours)
    _put_cpu(cw, smallest, [1.0] * hours)
    _put_cpu(cw, few_points, [1.0] * 24)

    opt_in = ClientError({"Error": {"Code": "OptInRequiredException", "Message": "opt in"}}, "GetEC2InstanceRecommendations")
    findings = check_oversized_instances(ec2, cw, REGION, compute_optimizer_client=FakeComputeOptimizer(error=opt_in))

    assert [f.resource_id for f in findings] == [idle]
    f = findings[0]
    assert f.metadata["suggested_type"] == "m5.large"
    assert f.metadata["compute_optimizer"] == "not enabled"
    assert f.estimated_monthly_cost_usd == round(ec2_monthly_cost("m5.xlarge") - ec2_monthly_cost("m5.large"), 2)
    assert "check memory" in f.reason


def _report(findings):
    waste = [f for f in findings if f["resource_type"] != "ec2_downsize"]
    down = [f for f in findings if f["resource_type"] == "ec2_downsize"]
    return {
        "account_id": "123456789012", "regions_scanned": [REGION], "errors": [],
        "total_estimated_monthly_waste_usd": sum(f["estimated_monthly_cost_usd"] for f in waste),
        "total_estimated_monthly_downsizing_savings_usd": sum(f["estimated_monthly_cost_usd"] for f in down),
        "finding_count": len(findings), "findings": findings,
    }


def _f(rtype, rid, cost, source=None):
    return {"resource_type": rtype, "resource_id": rid, "region": REGION, "reason": "x",
            "estimated_monthly_cost_usd": cost, "metadata": {"source": source} if source else {}}


def test_downsizing_is_a_separate_section_and_not_in_the_waste_total():
    report = _report([_f("nat_gateway", "nat-1", 32.85), _f("ec2_downsize", "i-1", 70.08, "cloudwatch_cpu")])

    text = format_text_report(report)
    assert "Found 1 idle resource(s), estimated $32.85/month" in text
    assert "Downsizing candidates: 1, could save about $70.08/month" in text
    assert "Compute Optimizer is not enabled" in text
    assert text.index("nat-1") < text.index("Downsizing candidates") < text.index("i-1")

    slack = _format_slack_payload(report)["text"]
    assert "*Downsizing candidates*: 1" in slack and "$32.85/month* wasted" in slack


def test_only_downsizing_candidates_is_not_a_clean_account():
    text = format_text_report(_report([_f("ec2_downsize", "i-1", 70.08, "compute_optimizer")]))

    assert "No idle resources found." in text
    assert "Clean account" not in text
    assert "Compute Optimizer is not enabled" not in text
