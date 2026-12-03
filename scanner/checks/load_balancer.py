"""Application and Network Load Balancers with nothing behind them or no
traffic through them.

A load balancer bills by the hour whether or not anything uses it, and they
are easy to forget: the service behind it gets deleted, the target group
empties, the load balancer stays. We flag one when none of its target groups
has a registered target, or when CloudWatch shows no requests ( ALB ) or no
new flows ( NLB ) in the lookback window. ALBs publish no RequestCount at all
for idle periods, so missing datapoints count as zero.
"""
from datetime import datetime, timedelta, timezone

from botocore.exceptions import ClientError

from ..models import Finding
from ..pricing import ELB_MONTHLY

LOOKBACK_DAYS = 7
MIN_AGE_DAYS = 7

_METRIC = {
    "application": ("AWS/ApplicationELB", "RequestCount", "requests"),
    "network": ("AWS/NetworkELB", "NewFlowCount", "new connections"),
}


def _registered_targets(elbv2_client, lb_arn: str) -> int:
    count = 0
    try:
        for page in elbv2_client.get_paginator("describe_target_groups").paginate(LoadBalancerArn=lb_arn):
            for tg in page["TargetGroups"]:
                health = elbv2_client.describe_target_health(TargetGroupArn=tg["TargetGroupArn"])
                count += len(health.get("TargetHealthDescriptions", []))
    except ClientError as exc:
        # A load balancer with no target groups at all can answer "not found"
        if exc.response.get("Error", {}).get("Code") != "TargetGroupNotFound":
            raise
    return count


def _traffic(cloudwatch_client, namespace: str, metric: str, lb_arn: str, start, end) -> float:
    dimension = lb_arn.split(":loadbalancer/", 1)[-1]  # app/name/id or net/name/id
    resp = cloudwatch_client.get_metric_statistics(
        Namespace=namespace,
        MetricName=metric,
        Dimensions=[{"Name": "LoadBalancer", "Value": dimension}],
        StartTime=start,
        EndTime=end,
        Period=86400,
        Statistics=["Sum"],
    )
    return sum(p["Sum"] for p in resp.get("Datapoints", []))


def check_idle_load_balancers(ec2_client, cloudwatch_client, region: str, elbv2_client=None) -> list[Finding]:
    findings = []
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=LOOKBACK_DAYS)

    for page in elbv2_client.get_paginator("describe_load_balancers").paginate():
        for lb in page["LoadBalancers"]:
            lb_type = lb.get("Type")
            if lb_type not in _METRIC or lb.get("State", {}).get("Code") != "active":
                continue
            created = lb.get("CreatedTime")
            if created and (end - created).days < MIN_AGE_DAYS:
                continue

            arn = lb["LoadBalancerArn"]
            namespace, metric, unit = _METRIC[lb_type]
            targets = _registered_targets(elbv2_client, arn)
            if targets == 0:
                reason = f"{lb_type.capitalize()} load balancer has no registered targets in any target group."
                traffic = None
            else:
                traffic = _traffic(cloudwatch_client, namespace, metric, arn, start, end)
                if traffic > 0:
                    continue
                reason = f"{lb_type.capitalize()} load balancer had no {unit} in the last {LOOKBACK_DAYS} days."

            findings.append(
                Finding(
                    resource_type="load_balancer",
                    resource_id=lb["LoadBalancerName"],
                    region=region,
                    reason=reason,
                    estimated_monthly_cost_usd=ELB_MONTHLY,
                    metadata={
                        "arn": arn,
                        "type": lb_type,
                        "dns_name": lb.get("DNSName"),
                        "vpc_id": lb.get("VpcId"),
                        "registered_targets": targets,
                        "traffic_in_window": traffic,
                        "lookback_days": LOOKBACK_DAYS,
                    },
                    console_url=f"https://{region}.console.aws.amazon.com/ec2/home?region={region}#LoadBalancers:search={lb['LoadBalancerName']}",
                )
            )
    return findings
