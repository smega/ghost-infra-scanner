"""EC2 instances much bigger than their workload.

Unlike the other checks this is a judgement, not a fact, so the findings go
in a separate "downsizing candidates" section of the report.

When the account has opted in to AWS Compute Optimizer ( free ), we report
its over-provisioned recommendations: it looks at peaks, and at memory where
the CloudWatch agent publishes it, so it beats anything we could compute.

When it is off or not readable, we fall back to a deliberately conservative
CPU-only check: running for 14+ days, average CPU under 5 % and peak under
20 % over the last 14 days, not a burstable t-family instance, not Spot, and
a smaller size exists in the same family. CloudWatch has no memory metric
without the agent, so these findings tell the reader to check memory first.
"""
from datetime import datetime, timedelta, timezone

from botocore.exceptions import BotoCoreError, ClientError

from ..models import Finding
from ..pricing import ec2_monthly_cost, ec2_one_size_down

LOOKBACK_DAYS = 14
MIN_AGE_DAYS = 14  # a fresh instance hasn't shown its real load yet
MIN_HOURS_OF_DATA = 7 * 24  # at least a week of hourly datapoints
AVG_CPU_BELOW = 5.0
PEAK_CPU_BELOW = 20.0
BURSTABLE_PREFIXES = ("t2.", "t3.", "t3a.", "t4g.")


def _console(region: str, instance_id: str) -> str:
    return f"https://{region}.console.aws.amazon.com/ec2/home?region={region}#InstanceDetails:instanceId={instance_id}"


def _compute_optimizer_findings(client, region: str) -> list[Finding]:
    findings = []
    token = None
    while True:
        kwargs = {"filters": [{"name": "Finding", "values": ["Overprovisioned"]}]}
        if token:
            kwargs["nextToken"] = token
        resp = client.get_ec2_instance_recommendations(**kwargs)
        for rec in resp.get("instanceRecommendations", []):
            options = sorted(rec.get("recommendationOptions", []), key=lambda o: o.get("rank", 99))
            if not options:
                continue
            best = options[0]
            current = rec.get("currentInstanceType", "")
            target = best.get("instanceType", "")
            savings = (best.get("savingsOpportunity") or {}).get("estimatedMonthlySavings", {}).get("value")
            if savings is None:
                now_cost, new_cost = ec2_monthly_cost(current), ec2_monthly_cost(target)
                savings = now_cost - new_cost if now_cost is not None and new_cost is not None else 0.0
            instance_id = rec["instanceArn"].rsplit("/", 1)[-1]

            findings.append(
                Finding(
                    resource_type="ec2_downsize",
                    resource_id=instance_id,
                    region=region,
                    reason=f"Compute Optimizer: {current} is over-provisioned, {target} would do.",
                    estimated_monthly_cost_usd=round(float(savings), 2),
                    metadata={
                        "source": "compute_optimizer",
                        "current_type": current,
                        "suggested_type": target,
                        "performance_risk": best.get("performanceRisk"),
                        "finding_reasons": rec.get("findingReasonCodes", []),
                        "name_tag": rec.get("instanceName"),
                        "lookback_days": rec.get("lookBackPeriodInDays"),
                    },
                    console_url=_console(region, instance_id),
                )
            )
        token = resp.get("nextToken")
        if not token:
            return findings


def _cpu_stats(cloudwatch_client, instance_id: str, start, end):
    resp = cloudwatch_client.get_metric_statistics(
        Namespace="AWS/EC2",
        MetricName="CPUUtilization",
        Dimensions=[{"Name": "InstanceId", "Value": instance_id}],
        StartTime=start,
        EndTime=end,
        Period=3600,
        Statistics=["Average", "Maximum"],
    )
    points = resp.get("Datapoints", [])
    if len(points) < MIN_HOURS_OF_DATA:
        return None
    return sum(p["Average"] for p in points) / len(points), max(p["Maximum"] for p in points)


def _cpu_findings(ec2_client, cloudwatch_client, region: str, why_fallback: str) -> list[Finding]:
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=LOOKBACK_DAYS)
    findings = []
    for page in ec2_client.get_paginator("describe_instances").paginate(
        Filters=[{"Name": "instance-state-name", "Values": ["running"]}]
    ):
        for reservation in page["Reservations"]:
            for inst in reservation["Instances"]:
                instance_type = inst.get("InstanceType", "")
                if instance_type.startswith(BURSTABLE_PREFIXES) or inst.get("InstanceLifecycle") == "spot":
                    continue
                launched = inst.get("LaunchTime")
                if launched and (end - launched).days < MIN_AGE_DAYS:
                    continue
                target = ec2_one_size_down(instance_type)
                if not target:
                    continue

                instance_id = inst["InstanceId"]
                stats = _cpu_stats(cloudwatch_client, instance_id, start, end)
                if stats is None:
                    continue
                avg, peak = stats
                if avg >= AVG_CPU_BELOW or peak >= PEAK_CPU_BELOW:
                    continue

                savings = ec2_monthly_cost(instance_type) - ec2_monthly_cost(target)
                tags = {t["Key"]: t["Value"] for t in inst.get("Tags", [])}
                findings.append(
                    Finding(
                        resource_type="ec2_downsize",
                        resource_id=instance_id,
                        region=region,
                        reason=(
                            f"{instance_type} averaged {avg:.1f}% CPU ( peak {peak:.0f}% ) over {LOOKBACK_DAYS} days, "
                            f"{target} is likely enough. CPU only: check memory before resizing."
                        ),
                        estimated_monthly_cost_usd=round(savings, 2),
                        metadata={
                            "source": "cloudwatch_cpu",
                            "compute_optimizer": why_fallback,
                            "current_type": instance_type,
                            "suggested_type": target,
                            "avg_cpu_percent": round(avg, 2),
                            "peak_cpu_percent": round(peak, 2),
                            "auto_scaling_group": tags.get("aws:autoscaling:groupName"),
                            "name_tag": tags.get("Name"),
                            "lookback_days": LOOKBACK_DAYS,
                        },
                        console_url=_console(region, instance_id),
                    )
                )
    return findings


def check_oversized_instances(ec2_client, cloudwatch_client, region: str, compute_optimizer_client=None) -> list[Finding]:
    try:
        return _compute_optimizer_findings(compute_optimizer_client, region)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        why = "not enabled" if code == "OptInRequiredException" else f"not readable ( {code or 'error'} )"
    except BotoCoreError:
        why = "not available in this region"
    return _cpu_findings(ec2_client, cloudwatch_client, region, why)
