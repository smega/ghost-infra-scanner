"""RDS snapshots whose database no longer exists.

Manual snapshots survive the database they were taken from, and once the
database is gone the free backup allowance goes with it, so every GB bills.
Taking a final snapshot before deleting a test database is good practice;
keeping it for two years is usually an accident.
"""
from ..models import Finding
from ..pricing import rds_snapshot_monthly_cost


def check_orphaned_rds_snapshots(ec2_client, cloudwatch_client, region: str, rds_client=None) -> list[Finding]:
    existing = set()
    for page in rds_client.get_paginator("describe_db_instances").paginate():
        existing.update(db["DBInstanceIdentifier"] for db in page["DBInstances"])

    findings = []
    for page in rds_client.get_paginator("describe_db_snapshots").paginate():
        for snap in page["DBSnapshots"]:
            source = snap.get("DBInstanceIdentifier")
            if source in existing or snap.get("Status") not in (None, "available"):
                continue

            snapshot_id = snap["DBSnapshotIdentifier"]
            size_gb = int(snap.get("AllocatedStorage") or 0)
            created = snap.get("SnapshotCreateTime")

            findings.append(
                Finding(
                    resource_type="rds_snapshot",
                    resource_id=snapshot_id,
                    region=region,
                    reason=f"Snapshot of database {source or 'unknown'} ({size_gb} GB): the database no longer exists.",
                    estimated_monthly_cost_usd=rds_snapshot_monthly_cost(size_gb),
                    metadata={
                        "source_db_instance": source,
                        "allocated_storage_gb": size_gb,
                        "engine": snap.get("Engine"),
                        "snapshot_type": snap.get("SnapshotType"),
                        "created": created.isoformat() if created else None,
                    },
                    console_url=f"https://{region}.console.aws.amazon.com/rds/home?region={region}#db-snapshot:id={snapshot_id}",
                )
            )
    return findings
