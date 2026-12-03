from datetime import datetime, timedelta, timezone

import boto3
from moto import mock_aws

from scanner import core
from scanner.checks import load_balancer, rds_idle
from scanner.checks.load_balancer import check_idle_load_balancers
from scanner.checks.rds_idle import check_idle_rds_instances
from scanner.checks.rds_snapshot import check_orphaned_rds_snapshots
from scanner.checks.stopped_instance import check_long_stopped_instances, stopped_since

REGION = "us-east-1"


def _db(rds, name, cls="db.t3.micro", multi_az=False):
    rds.create_db_instance(
        DBInstanceIdentifier=name, DBInstanceClass=cls, Engine="postgres", AllocatedStorage=100,
        MasterUsername="admin", MasterUserPassword="password123", MultiAZ=multi_az,
    )


def _connections(cw, db_id, value):
    cw.put_metric_data(
        Namespace="AWS/RDS",
        MetricData=[{
            "MetricName": "DatabaseConnections",
            "Dimensions": [{"Name": "DBInstanceIdentifier", "Value": db_id}],
            "Timestamp": datetime.now(timezone.utc) - timedelta(hours=2),
            "Value": value,
        }],
    )


# RDS idle

@mock_aws
def test_idle_rds_flags_zero_connections_only(monkeypatch):
    monkeypatch.setattr(rds_idle, "MIN_AGE_DAYS", 0)
    rds, cw = boto3.client("rds", REGION), boto3.client("cloudwatch", REGION)
    _db(rds, "idle-db", multi_az=True)
    _db(rds, "busy-db")
    _db(rds, "no-metrics-db")
    _connections(cw, "idle-db", 0)
    _connections(cw, "busy-db", 4)

    findings = check_idle_rds_instances(None, cw, REGION, rds_client=rds)

    assert [f.resource_id for f in findings] == ["idle-db"]
    # db.t3.micro Multi-AZ: ( 0.017 * 730 + 100 GB * 0.115 ) * 2
    assert findings[0].estimated_monthly_cost_usd == round((0.017 * 730 + 11.5) * 2, 2)
    assert findings[0].metadata["instance_class_priced"] is True


@mock_aws
def test_idle_rds_unknown_class_is_priced_by_storage_and_says_so(monkeypatch):
    monkeypatch.setattr(rds_idle, "MIN_AGE_DAYS", 0)
    rds, cw = boto3.client("rds", REGION), boto3.client("cloudwatch", REGION)
    _db(rds, "big-db", cls="db.x2iedn.24xlarge")
    _connections(cw, "big-db", 0)

    finding = check_idle_rds_instances(None, cw, REGION, rds_client=rds)[0]

    assert finding.estimated_monthly_cost_usd == 11.5
    assert "storage only" in finding.reason


@mock_aws
def test_idle_rds_skips_new_databases():
    rds, cw = boto3.client("rds", REGION), boto3.client("cloudwatch", REGION)
    _db(rds, "fresh-db")
    _connections(cw, "fresh-db", 0)

    assert check_idle_rds_instances(None, cw, REGION, rds_client=rds) == []


# RDS snapshots

@mock_aws
def test_orphaned_rds_snapshot_flagged_after_database_is_deleted():
    rds = boto3.client("rds", REGION)
    _db(rds, "gone-db")
    _db(rds, "live-db")
    rds.create_db_snapshot(DBInstanceIdentifier="gone-db", DBSnapshotIdentifier="gone-final")
    rds.create_db_snapshot(DBInstanceIdentifier="live-db", DBSnapshotIdentifier="live-backup")
    rds.delete_db_instance(DBInstanceIdentifier="gone-db", SkipFinalSnapshot=True)

    findings = check_orphaned_rds_snapshots(None, None, REGION, rds_client=rds)

    assert [f.resource_id for f in findings] == ["gone-final"]
    assert findings[0].estimated_monthly_cost_usd == 9.5  # 100 GB * 0.095


# Load balancers

def _vpc(ec2):
    vpc = ec2.create_vpc(CidrBlock="10.0.0.0/16")["Vpc"]["VpcId"]
    subnets = [
        ec2.create_subnet(VpcId=vpc, CidrBlock=f"10.0.{i}.0/24", AvailabilityZone=f"{REGION}{az}")["Subnet"]["SubnetId"]
        for i, az in enumerate("ab")
    ]
    return vpc, subnets


@mock_aws
def test_load_balancer_without_targets_is_flagged(monkeypatch):
    monkeypatch.setattr(load_balancer, "MIN_AGE_DAYS", 0)
    ec2, elb, cw = boto3.client("ec2", REGION), boto3.client("elbv2", REGION), boto3.client("cloudwatch", REGION)
    vpc, subnets = _vpc(ec2)

    empty = elb.create_load_balancer(Name="empty-alb", Subnets=subnets)["LoadBalancers"][0]
    elb.create_target_group(Name="empty-tg", Protocol="HTTP", Port=80, VpcId=vpc)

    busy = elb.create_load_balancer(Name="busy-alb", Subnets=subnets)["LoadBalancers"][0]
    tg = elb.create_target_group(Name="busy-tg", Protocol="HTTP", Port=80, VpcId=vpc)["TargetGroups"][0]
    elb.create_listener(LoadBalancerArn=busy["LoadBalancerArn"], Protocol="HTTP", Port=80,
                        DefaultActions=[{"Type": "forward", "TargetGroupArn": tg["TargetGroupArn"]}])
    instance = ec2.run_instances(ImageId="ami-12345678", MinCount=1, MaxCount=1, SubnetId=subnets[0])["Instances"][0]
    elb.register_targets(TargetGroupArn=tg["TargetGroupArn"], Targets=[{"Id": instance["InstanceId"]}])
    cw.put_metric_data(Namespace="AWS/ApplicationELB", MetricData=[{
        "MetricName": "RequestCount",
        "Dimensions": [{"Name": "LoadBalancer", "Value": busy["LoadBalancerArn"].split(":loadbalancer/")[1]}],
        "Timestamp": datetime.now(timezone.utc) - timedelta(hours=2),
        "Value": 1200,
    }])

    findings = check_idle_load_balancers(ec2, cw, REGION, elbv2_client=elb)

    assert [f.resource_id for f in findings] == ["empty-alb"]
    assert findings[0].metadata["registered_targets"] == 0
    assert empty["LoadBalancerArn"] == findings[0].metadata["arn"]


@mock_aws
def test_load_balancer_with_targets_but_no_traffic_is_flagged(monkeypatch):
    monkeypatch.setattr(load_balancer, "MIN_AGE_DAYS", 0)
    ec2, elb, cw = boto3.client("ec2", REGION), boto3.client("elbv2", REGION), boto3.client("cloudwatch", REGION)
    vpc, subnets = _vpc(ec2)
    lb = elb.create_load_balancer(Name="quiet-alb", Subnets=subnets)["LoadBalancers"][0]
    tg = elb.create_target_group(Name="quiet-tg", Protocol="HTTP", Port=80, VpcId=vpc)["TargetGroups"][0]
    elb.create_listener(LoadBalancerArn=lb["LoadBalancerArn"], Protocol="HTTP", Port=80,
                        DefaultActions=[{"Type": "forward", "TargetGroupArn": tg["TargetGroupArn"]}])
    instance = ec2.run_instances(ImageId="ami-12345678", MinCount=1, MaxCount=1, SubnetId=subnets[0])["Instances"][0]
    elb.register_targets(TargetGroupArn=tg["TargetGroupArn"], Targets=[{"Id": instance["InstanceId"]}])

    findings = check_idle_load_balancers(ec2, cw, REGION, elbv2_client=elb)

    assert len(findings) == 1
    assert "no requests" in findings[0].reason
    assert findings[0].estimated_monthly_cost_usd == 16.43


# Stopped instances

def test_stopped_since_parses_gmt_and_utc_and_ignores_rest():
    assert stopped_since("User initiated (2026-10-01 12:00:00 GMT)") == datetime(2026, 10, 1, 12, tzinfo=timezone.utc)
    assert stopped_since("User initiated (2026-10-01 12:00:00 UTC)") is not None
    assert stopped_since("") is None
    assert stopped_since("Server.SpotInstanceTermination") is None


@mock_aws
def test_long_stopped_instance_flagged_with_its_volume_and_eip(monkeypatch):
    ec2 = boto3.client("ec2", REGION)
    old = ec2.run_instances(ImageId="ami-12345678", MinCount=1, MaxCount=1)["Instances"][0]["InstanceId"]
    recent = ec2.run_instances(ImageId="ami-12345678", MinCount=1, MaxCount=1)["Instances"][0]["InstanceId"]
    ec2.run_instances(ImageId="ami-12345678", MinCount=1, MaxCount=1)  # running, ignored
    ec2.stop_instances(InstanceIds=[old, recent])
    alloc = ec2.allocate_address(Domain="vpc")["AllocationId"]
    ec2.associate_address(AllocationId=alloc, InstanceId=old)

    long_ago = (datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%d %H:%M:%S")
    real_paginator = ec2.get_paginator

    def patched(name):
        paginator = real_paginator(name)
        if name != "describe_instances":
            return paginator

        class P:
            def paginate(self, **kw):
                for page in paginator.paginate(**kw):
                    for r in page["Reservations"]:
                        for i in r["Instances"]:
                            if i["InstanceId"] == old:
                                i["StateTransitionReason"] = f"User initiated ({long_ago} GMT)"
                    yield page
        return P()

    monkeypatch.setattr(ec2, "get_paginator", patched)
    findings = check_long_stopped_instances(ec2, None, REGION)

    assert [f.resource_id for f in findings] == [old]
    f = findings[0]
    assert f.metadata["stopped_days"] == 45
    assert f.metadata["has_elastic_ip"] is True
    assert f.estimated_monthly_cost_usd > 3.65


# Runner

@mock_aws
def test_run_scan_hands_checks_the_clients_they_ask_for(monkeypatch):
    seen = {}

    def needs_rds(ec2, cloudwatch, region, rds_client=None):
        seen["rds"] = rds_client.meta.service_model.service_name
        return []

    monkeypatch.setattr(core, "ALL_CHECKS", [needs_rds])
    report = run = core.run_scan(regions=[REGION])

    assert seen == {"rds": "rds"}
    assert run["errors"] == [] and report["regions_scanned"] == [REGION]
