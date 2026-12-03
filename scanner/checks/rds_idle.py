"""RDS instances nobody has connected to in the lookback window.

Test and staging databases outlive the environments they served more often
than anything else, and they are usually the most expensive ghost in the
account. We flag an available instance only when CloudWatch has datapoints
for it and the maximum DatabaseConnections over the whole window is zero.
No datapoints means we don't know, so we stay quiet.
"""
from datetime import datetime, timedelta, timezone

from ..models import Finding
from ..pricing import rds_instance_monthly_cost

LOOKBACK_DAYS = 7
MIN_AGE_DAYS = 7  # a brand new database with no connections yet is not a ghost


def _max_connections(cloudwatch_client, db_id: str, start, end):
    resp = cloudwatch_client.get_metric_statistics(
        Namespace="AWS/RDS",
        MetricName="DatabaseConnections",
        Dimensions=[{"Name": "DBInstanceIdentifier", "Value": db_id}],
        StartTime=start,
        EndTime=end,
        Period=86400,
        Statistics=["Maximum"],
    )
    points = resp.get("Datapoints", [])
    if not points:
        return None
    return max(p["Maximum"] for p in points)


def check_idle_rds_instances(ec2_client, cloudwatch_client, region: str, rds_client=None) -> list[Finding]:
    findings = []
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=LOOKBACK_DAYS)

    for page in rds_client.get_paginator("describe_db_instances").paginate():
        for db in page["DBInstances"]:
            if db.get("DBInstanceStatus") != "available":
                continue
            created = db.get("InstanceCreateTime")
            if created and (end - created).days < MIN_AGE_DAYS:
                continue

            db_id = db["DBInstanceIdentifier"]
            peak = _max_connections(cloudwatch_client, db_id, start, end)
            if peak is None or peak > 0:
                continue

            instance_class = db["DBInstanceClass"]
            multi_az = bool(db.get("MultiAZ"))
            storage_type = db.get("StorageType", "gp2")
            allocated = int(db.get("AllocatedStorage") or 0)
            if db.get("Engine", "").startswith("aurora"):
                allocated = 0  # Aurora storage is billed on the cluster, not the instance
            cost, class_priced = rds_instance_monthly_cost(instance_class, multi_az, storage_type, allocated)

            reason = (
                f"{db.get('Engine', 'RDS')} {instance_class}{' Multi-AZ' if multi_az else ''} "
                f"had no connections in the last {LOOKBACK_DAYS} days."
            )
            if not class_priced:
                reason += " Cost shows storage only, the instance hours come on top."

            findings.append(
                Finding(
                    resource_type="rds_instance",
                    resource_id=db_id,
                    region=region,
                    reason=reason,
                    estimated_monthly_cost_usd=cost,
                    metadata={
                        "engine": db.get("Engine"),
                        "instance_class": instance_class,
                        "multi_az": multi_az,
                        "storage_type": storage_type,
                        "allocated_storage_gb": allocated,
                        "instance_class_priced": class_priced,
                        "lookback_days": LOOKBACK_DAYS,
                    },
                    console_url=f"https://{region}.console.aws.amazon.com/rds/home?region={region}#database:id={db_id}",
                )
            )
    return findings
