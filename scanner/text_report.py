from .models import is_downsizing, resource_label

CPU_ONLY_NOTE = (
    "CPU-only estimates: AWS Compute Optimizer is not enabled. It's free and also weighs peaks and memory, "
    "turn it on under Compute Optimizer in the console."
)


def _finding_lines(findings: list) -> list:
    label_width = max(len(resource_label(f["resource_type"])) for f in findings)
    lines = []
    for f in sorted(findings, key=lambda f: f["estimated_monthly_cost_usd"], reverse=True):
        cost = f"${f['estimated_monthly_cost_usd']:,.2f}/mo"
        lines.append(f"  {cost:>12}  {resource_label(f['resource_type']):<{label_width}}  {f['resource_id']}  ({f['region']})")
        lines.append(f"  {'':>12}  {f['reason']}")
    return lines


def uses_cpu_fallback(findings: list) -> bool:
    return any(f.get("metadata", {}).get("source") == "cloudwatch_cpu" for f in findings)


def format_text_report(report: dict) -> str:
    waste = [f for f in report["findings"] if not is_downsizing(f)]
    downsizing = [f for f in report["findings"] if is_downsizing(f)]
    total = report["total_estimated_monthly_waste_usd"]
    regions = report["regions_scanned"]

    region_word = "region" if len(regions) == 1 else "regions"
    lines = [f"Ghost infrastructure scan, account {report['account_id']} ({len(regions)} {region_word} scanned)", ""]

    if not waste and not downsizing and report["errors"]:
        lines.append("Nothing found, but some checks could not run, so this is not a clean bill of health.")
    elif not waste and not downsizing:
        lines.append("Nothing found. Clean account.")
    else:
        if waste:
            lines.append(
                f"Found {len(waste)} idle resource(s), estimated ${total:,.2f}/month (${total * 12:,.0f}/year) wasted."
            )
            lines.append("")
            lines.extend(_finding_lines(waste))
        else:
            lines.append("No idle resources found.")
        if downsizing:
            saving = report.get("total_estimated_monthly_downsizing_savings_usd",
                                sum(f["estimated_monthly_cost_usd"] for f in downsizing))
            lines.append("")
            lines.append(f"Downsizing candidates: {len(downsizing)}, could save about ${saving:,.2f}/month if resized.")
            lines.append("")
            lines.extend(_finding_lines(downsizing))
            if uses_cpu_fallback(downsizing):
                lines.append("")
                lines.append(CPU_ONLY_NOTE)
        lines.append("")
        lines.append("Costs are ballpark on-demand list prices, not invoice lines. Use --format json for the full report.")

    if report["errors"]:
        lines.append("")
        lines.append(f"{len(report['errors'])} check(s) failed:")
        for err in report["errors"]:
            check = f" {err['check']}" if err.get("check") else ""
            lines.append(f"  {err['region']}{check}: {err['error']}")

    return "\n".join(lines)
