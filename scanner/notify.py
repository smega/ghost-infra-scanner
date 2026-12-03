import json
import urllib.request

from .models import is_downsizing, resource_label
from .text_report import CPU_ONLY_NOTE, uses_cpu_fallback

MAX_ITEMS_IN_MESSAGE = 10


def _format_slack_payload(report: dict) -> dict:
    findings = [f for f in report["findings"] if not is_downsizing(f)]
    downsizing = [f for f in report["findings"] if is_downsizing(f)]
    total = report["total_estimated_monthly_waste_usd"]
    account_id = report["account_id"]

    errors = report.get("errors", [])
    if not findings and not downsizing and errors:
        text = (
            f"⚠️ *Ghost Infrastructure scan* for `{account_id}`: nothing found, but {len(errors)} check(s) "
            "failed, so this is not a clean bill of health. See the JSON report for details."
        )
        return {"text": text}
    if not findings and not downsizing:
        text = f"✅ *Ghost Infrastructure scan* for `{account_id}`: nothing found. Clean account."
        return {"text": text}

    lines = [
        f"👻 *Ghost Infrastructure Report*, account `{account_id}`",
        f"Found *{len(findings)}* idle resource(s), estimated *${total}/month* wasted." if findings
        else "No idle resources found.",
        "",
    ]

    sorted_findings = sorted(findings, key=lambda f: f["estimated_monthly_cost_usd"], reverse=True)
    for f in sorted_findings[:MAX_ITEMS_IN_MESSAGE]:
        label = resource_label(f["resource_type"])
        lines.append(
            f"• *{label}* `{f['resource_id']}` ({f['region']}): "
            f"${f['estimated_monthly_cost_usd']}/mo. {f['reason']}"
            + (f" <{f['console_url']}|Open in console>" if f.get("console_url") else "")
        )

    remaining = len(sorted_findings) - MAX_ITEMS_IN_MESSAGE
    if remaining > 0:
        lines.append(f"_…and {remaining} more. See the full JSON artifact for the complete list._")

    if downsizing:
        saving = report.get("total_estimated_monthly_downsizing_savings_usd", 0)
        lines += ["", f"*Downsizing candidates*: {len(downsizing)}, about *${saving}/month* if resized."]
        for f in sorted(downsizing, key=lambda f: f["estimated_monthly_cost_usd"], reverse=True)[:MAX_ITEMS_IN_MESSAGE]:
            lines.append(f"• `{f['resource_id']}` ({f['region']}): ~${f['estimated_monthly_cost_usd']}/mo. {f['reason']}")
        if uses_cpu_fallback(downsizing):
            lines.append(f"_{CPU_ONLY_NOTE}_")

    return {"text": "\n".join(lines)}


def send_slack_notification(webhook_url: str, report: dict) -> None:
    payload = _format_slack_payload(report)
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Slack webhook returned HTTP {resp.status}")
