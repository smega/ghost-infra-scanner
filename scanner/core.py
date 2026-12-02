from __future__ import annotations

import re
from datetime import datetime, timezone

import boto3

from . import __version__
from .checks import ALL_CHECKS


def _get_account_id(session: boto3.Session) -> str:
    return session.client("sts").get_caller_identity()["Account"]


def _regions_to_scan(session: boto3.Session, requested: list[str] | None) -> list[str]:
    if requested:
        return requested
    ec2 = session.client("ec2", region_name="us-east-1")
    resp = ec2.describe_regions(Filters=[{"Name": "opt-in-status", "Values": ["opt-in-not-required", "opted-in"]}])
    return sorted(r["RegionName"] for r in resp["Regions"])


def describe_error(exc: Exception) -> str:
    """Shorten AWS permission errors to the one action that's missing."""
    message = str(exc)
    missing = re.search(r"not authorized to perform: (\S+)", message)
    if missing:
        return f"missing IAM permission {missing.group(1)} (see iam/scan-policy.json)"
    return message


def run_scan(regions: list[str] | None = None, session: boto3.Session | None = None) -> dict:
    session = session or boto3.Session()
    account_id = _get_account_id(session)
    target_regions = _regions_to_scan(session, regions)

    all_findings = []
    scanned_regions = []
    errors = []

    for region in target_regions:
        ec2 = session.client("ec2", region_name=region)
        cloudwatch = session.client("cloudwatch", region_name=region)
        checks_ok = 0
        for check in ALL_CHECKS:
            try:
                all_findings.extend(f.to_dict() for f in check(ec2, cloudwatch, region))
                checks_ok += 1
            except Exception as exc:  # noqa: BLE001, one failing check shouldn't hide the others' findings
                errors.append({"region": region, "check": check.__name__, "error": describe_error(exc)})
        if checks_ok:
            scanned_regions.append(region)

    total_waste = round(sum(f["estimated_monthly_cost_usd"] for f in all_findings), 2)

    return {
        "scanner_version": __version__,
        "scan_time": datetime.now(timezone.utc).isoformat(),
        "account_id": account_id,
        "regions_scanned": scanned_regions,
        "errors": errors,
        "total_estimated_monthly_waste_usd": total_waste,
        "finding_count": len(all_findings),
        "findings": all_findings,
    }
