from .ami import check_unused_amis
from .ebs import check_unattached_volumes
from .ec2_downsize import check_oversized_instances
from .eip import check_unassociated_addresses
from .load_balancer import check_idle_load_balancers
from .nat_gateway import check_idle_nat_gateways
from .rds_idle import check_idle_rds_instances
from .rds_snapshot import check_orphaned_rds_snapshots
from .snapshot import check_orphaned_snapshots
from .stopped_instance import check_long_stopped_instances

ALL_CHECKS = [
    check_unattached_volumes,
    check_unassociated_addresses,
    check_idle_nat_gateways,
    check_orphaned_snapshots,
    check_unused_amis,
    check_long_stopped_instances,
    check_idle_load_balancers,
    check_idle_rds_instances,
    check_orphaned_rds_snapshots,
    check_oversized_instances,
]
