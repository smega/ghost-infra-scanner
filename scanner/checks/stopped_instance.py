"""EC2 instances stopped for a long time.

A stopped instance costs nothing in compute, but its EBS volumes and any
Elastic IP on it keep billing. An instance stopped for a month or more is
usually one somebody meant to delete. AWS only records the stop time in the
free-text StateTransitionReason, "User initiated (2026-10-01 12:00:00 GMT)";
when that can't be parsed we skip the instance rather than guess.
"""
import re
from datetime import datetime, timezone

from ..models import Finding
from ..pricing import EIP_MONTHLY, ebs_monthly_cost

MIN_STOPPED_DAYS = 30
_STOPPED_AT = re.compile(r"\((\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (?:GMT|UTC)\)")


def stopped_since(reason: str):
    match = _STOPPED_AT.search(reason or "")
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def check_long_stopped_instances(ec2_client, cloudwatch_client, region: str) -> list[Finding]:
    now = datetime.now(timezone.utc)
    stopped = []
    for page in ec2_client.get_paginator("describe_instances").paginate(
        Filters=[{"Name": "instance-state-name", "Values": ["stopped"]}]
    ):
        for reservation in page["Reservations"]:
            for inst in reservation["Instances"]:
                since = stopped_since(inst.get("StateTransitionReason", ""))
                if since and (now - since).days >= MIN_STOPPED_DAYS:
                    stopped.append((inst, since))
    if not stopped:
        return []

    eip_instances = {
        a["InstanceId"] for a in ec2_client.describe_addresses().get("Addresses", []) if a.get("InstanceId")
    }

    findings = []
    for inst, since in stopped:
        instance_id = inst["InstanceId"]
        volume_ids = [
            b["Ebs"]["VolumeId"] for b in inst.get("BlockDeviceMappings", []) if b.get("Ebs", {}).get("VolumeId")
        ]
        volumes = ec2_client.describe_volumes(VolumeIds=volume_ids)["Volumes"] if volume_ids else []
        storage_gb = sum(v["Size"] for v in volumes)
        cost = sum(ebs_monthly_cost(v["VolumeType"], v["Size"]) for v in volumes)
        has_eip = instance_id in eip_instances
        if has_eip:
            cost += EIP_MONTHLY

        days = (now - since).days
        name_tag = next((t["Value"] for t in inst.get("Tags", []) if t["Key"] == "Name"), None)
        extra = " and an Elastic IP" if has_eip else ""

        findings.append(
            Finding(
                resource_type="stopped_instance",
                resource_id=instance_id,
                region=region,
                reason=f"{inst.get('InstanceType', 'Instance')} stopped for {days} days, still paying for {storage_gb} GB of EBS{extra}.",
                estimated_monthly_cost_usd=round(cost, 2),
                metadata={
                    "instance_type": inst.get("InstanceType"),
                    "stopped_since": since.isoformat(),
                    "stopped_days": days,
                    "volume_ids": volume_ids,
                    "storage_gb": storage_gb,
                    "has_elastic_ip": has_eip,
                    "name_tag": name_tag,
                },
                console_url=f"https://{region}.console.aws.amazon.com/ec2/home?region={region}#InstanceDetails:instanceId={instance_id}",
            )
        )
    return findings
