from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone


@dataclass
class Finding:
    resource_type: str
    resource_id: str
    region: str
    reason: str
    estimated_monthly_cost_usd: float
    detected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: dict = field(default_factory=dict)
    console_url: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


RESOURCE_LABELS = {
    "ebs_volume": "Unattached EBS volume",
    "elastic_ip": "Unassociated Elastic IP",
    "nat_gateway": "Idle NAT Gateway",
    "ebs_snapshot": "Orphaned EBS snapshot",
    "ami": "Unused AMI",
    "stopped_instance": "Long-stopped EC2 instance",
    "load_balancer": "Idle load balancer",
    "rds_instance": "Idle RDS database",
    "rds_snapshot": "Orphaned RDS snapshot",
    "ec2_downsize": "Oversized EC2 instance",
}

# Judgement calls, not certain waste: reported separately and left out of the
# wasted total.
DOWNSIZING_TYPES = {"ec2_downsize"}


def is_downsizing(finding: dict) -> bool:
    return finding["resource_type"] in DOWNSIZING_TYPES


def resource_label(resource_type: str) -> str:
    return RESOURCE_LABELS.get(resource_type, resource_type)
