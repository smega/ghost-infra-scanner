"""
Rough, static USD cost estimates for common AWS resources.

These are NOT pulled from the AWS Price List API or Cost Explorer. They are
conservative on-demand us-east-1 list prices, hardcoded, so the scanner only
ever needs read-only Describe/Get permissions (no ce:* / pricing:* access).
Treat every number here as "ballpark", not an invoice.
"""

HOURS_PER_MONTH = 730

# EBS volume type -> USD per GB-month (us-east-1, on-demand, Oct 2026 list price)
EBS_GB_MONTH = {
    "gp3": 0.08,
    "gp2": 0.10,
    "io1": 0.125,
    "io2": 0.125,
    "st1": 0.045,
    "sc1": 0.015,
    "standard": 0.05,
}
EBS_GB_MONTH_DEFAULT = 0.10

# Elastic IP: AWS started charging for ALL public IPv4 addresses in 2024,
# whether attached or not. An idle/unassociated EIP carries the same base
# hourly charge as an attached one. The "waste" here is that it's allocated
# and doing nothing, not that it's specifically more expensive while idle.
EIP_HOURLY = 0.005
EIP_MONTHLY = round(EIP_HOURLY * HOURS_PER_MONTH, 2)  # ~3.65 USD/month

# NAT Gateway: flat hourly charge regardless of traffic, plus per-GB
# data processing. An idle gateway still burns the full hourly charge.
NAT_GATEWAY_HOURLY = 0.045
NAT_GATEWAY_MONTHLY = round(NAT_GATEWAY_HOURLY * HOURS_PER_MONTH, 2)  # ~32.85 USD/month


def ebs_monthly_cost(volume_type: str, size_gb: int) -> float:
    rate = EBS_GB_MONTH.get(volume_type, EBS_GB_MONTH_DEFAULT)
    return round(rate * size_gb, 2)

# EBS snapshots: USD per GB-month. Snapshots are incremental, so the source
# volume size is an upper bound on what's actually stored and billed.
SNAPSHOT_GB_MONTH = {
    "standard": 0.05,
    "archive": 0.0125,
}


def snapshot_monthly_cost(size_gb: int, storage_tier: str = "standard") -> float:
    rate = SNAPSHOT_GB_MONTH.get(storage_tier, SNAPSHOT_GB_MONTH["standard"])
    return round(rate * size_gb, 2)

# Application and Network Load Balancers: flat hourly charge, plus capacity
# units on traffic. An idle one still pays the hourly part.
ELB_HOURLY = 0.0225
ELB_MONTHLY = round(ELB_HOURLY * HOURS_PER_MONTH, 2)  # ~16.43 USD/month

# RDS on-demand instance hours, single-AZ, MySQL / PostgreSQL ( us-east-1,
# Oct 2026 list price, rounded ). Multi-AZ doubles it. Classes not listed
# here are priced by storage only, and the finding says so.
RDS_INSTANCE_HOURLY = {
    "db.t3.micro": 0.017, "db.t3.small": 0.034, "db.t3.medium": 0.068,
    "db.t3.large": 0.136, "db.t3.xlarge": 0.272,
    "db.t4g.micro": 0.016, "db.t4g.small": 0.032, "db.t4g.medium": 0.065,
    "db.t4g.large": 0.129, "db.t4g.xlarge": 0.258,
    "db.m5.large": 0.171, "db.m5.xlarge": 0.342, "db.m5.2xlarge": 0.684,
    "db.m6g.large": 0.152, "db.m6g.xlarge": 0.304, "db.m6g.2xlarge": 0.608,
    "db.m6i.large": 0.171, "db.m6i.xlarge": 0.342, "db.m6i.2xlarge": 0.684,
    "db.m7g.large": 0.162, "db.m7g.xlarge": 0.324,
    "db.r5.large": 0.25, "db.r5.xlarge": 0.50, "db.r5.2xlarge": 1.00,
    "db.r6g.large": 0.225, "db.r6g.xlarge": 0.45, "db.r6g.2xlarge": 0.90,
    "db.r6i.large": 0.25, "db.r6i.xlarge": 0.50,
    "db.r7g.large": 0.239, "db.r7g.xlarge": 0.478,
}

# RDS storage, USD per GB-month ( single-AZ; Multi-AZ doubles it ).
RDS_STORAGE_GB_MONTH = {"gp2": 0.115, "gp3": 0.115, "io1": 0.125, "io2": 0.125, "standard": 0.10}
RDS_STORAGE_GB_MONTH_DEFAULT = 0.115

# RDS snapshot storage beyond the free backup allowance. The free allowance
# ends with the database, so an orphaned snapshot bills in full.
RDS_SNAPSHOT_GB_MONTH = 0.095


def rds_instance_monthly_cost(instance_class: str, multi_az: bool, storage_type: str, allocated_gb: int):
    """Return ( USD per month, whether the instance class was priced )."""
    factor = 2 if multi_az else 1
    storage = RDS_STORAGE_GB_MONTH.get(storage_type, RDS_STORAGE_GB_MONTH_DEFAULT) * allocated_gb * factor
    hourly = RDS_INSTANCE_HOURLY.get(instance_class)
    compute = hourly * HOURS_PER_MONTH * factor if hourly else 0.0
    return round(storage + compute, 2), hourly is not None


def rds_snapshot_monthly_cost(allocated_gb: int) -> float:
    return round(RDS_SNAPSHOT_GB_MONTH * allocated_gb, 2)
