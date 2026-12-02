from .models import resource_label


def format_text_report(report: dict) -> str:
    findings = report["findings"]
    total = report["total_estimated_monthly_waste_usd"]
    regions = report["regions_scanned"]

    region_word = "region" if len(regions) == 1 else "regions"
    lines = [f"Ghost infrastructure scan, account {report['account_id']} ({len(regions)} {region_word} scanned)", ""]

    if not findings and report["errors"]:
        lines.append("Nothing found, but some checks could not run, so this is not a clean bill of health.")
    elif not findings:
        lines.append("Nothing found. Clean account.")
    else:
        lines.append(
            f"Found {len(findings)} idle resource(s), estimated ${total:,.2f}/month (${total * 12:,.0f}/year) wasted."
        )
        lines.append("")
        label_width = max(len(resource_label(f["resource_type"])) for f in findings)
        for f in sorted(findings, key=lambda f: f["estimated_monthly_cost_usd"], reverse=True):
            cost = f"${f['estimated_monthly_cost_usd']:,.2f}/mo"
            lines.append(f"  {cost:>12}  {resource_label(f['resource_type']):<{label_width}}  {f['resource_id']}  ({f['region']})")
            lines.append(f"  {'':>12}  {f['reason']}")
        lines.append("")
        lines.append("Costs are ballpark on-demand list prices, not invoice lines. Use --format json for the full report.")

    if report["errors"]:
        lines.append("")
        lines.append(f"{len(report['errors'])} check(s) failed:")
        for err in report["errors"]:
            check = f" {err['check']}" if err.get("check") else ""
            lines.append(f"  {err['region']}{check}: {err['error']}")

    return "\n".join(lines)
