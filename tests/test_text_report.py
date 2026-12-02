from scanner.notify import _format_slack_payload
from scanner.text_report import format_text_report


def _report(findings, errors=None):
    return {
        "account_id": "123456789012",
        "regions_scanned": ["us-east-1", "eu-west-2"],
        "errors": errors or [],
        "total_estimated_monthly_waste_usd": round(sum(f["estimated_monthly_cost_usd"] for f in findings), 2),
        "finding_count": len(findings),
        "findings": findings,
    }


def _finding(resource_type, resource_id, cost):
    return {
        "resource_type": resource_type,
        "resource_id": resource_id,
        "region": "eu-west-2",
        "reason": "Left behind.",
        "estimated_monthly_cost_usd": cost,
    }


def test_text_report_lists_findings_by_cost_with_yearly_total():
    text = format_text_report(_report([
        _finding("ebs_snapshot", "snap-small", 1.5),
        _finding("nat_gateway", "nat-big", 32.85),
    ]))

    assert "estimated $34.35/month ($412/year)" in text
    assert text.index("nat-big") < text.index("snap-small")
    assert "Orphaned EBS snapshot" in text


def test_text_report_clean_account_and_region_errors():
    text = format_text_report(_report([], errors=[{"region": "ap-east-1", "error": "AccessDenied"}]))

    assert "Nothing found" in text
    assert "ap-east-1: AccessDenied" in text


def test_slack_payload_uses_readable_labels_for_every_check():
    payload = _format_slack_payload(_report([_finding("ami", "ami-1", 2.0), _finding("ebs_snapshot", "snap-1", 1.0)]))

    assert "Unused AMI" in payload["text"]
    assert "Orphaned EBS snapshot" in payload["text"]


def test_no_findings_with_errors_is_not_reported_as_clean():
    report = _report([], errors=[{"region": "eu-west-2", "check": "check_unused_amis", "error": "denied"}])

    assert "Clean account" not in format_text_report(report)
    assert "Clean account" not in _format_slack_payload(report)["text"]
