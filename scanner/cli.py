import argparse
import json
import os
import sys

from botocore.exceptions import BotoCoreError, ClientError

from .core import describe_error, run_scan
from .models import is_downsizing
from .notify import send_slack_notification
from .text_report import format_text_report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="ghost-infra-scanner",
        description="Find orphaned, idle AWS resources that are quietly costing you money.",
    )
    parser.add_argument(
        "--region",
        action="append",
        dest="regions",
        help="Limit the scan to this region. Repeatable. Default: all enabled regions.",
    )
    parser.add_argument(
        "--output",
        default="-",
        help="Write the JSON report here. Default: stdout ('-').",
    )
    parser.add_argument(
        "--format",
        choices=["auto", "text", "json"],
        default="auto",
        help="Report format on stdout. 'auto' prints a readable summary in a terminal and JSON when piped. Files are always JSON.",
    )
    parser.add_argument(
        "--slack-webhook-url",
        default=os.environ.get("SLACK_WEBHOOK_URL"),
        help="Post a summary to this Slack incoming webhook. Falls back to $SLACK_WEBHOOK_URL.",
    )
    parser.add_argument(
        "--fail-on-findings",
        action="store_true",
        help="Exit with a non-zero status if any ghost resources are found (useful for CI gating).",
    )
    args = parser.parse_args(argv)

    try:
        report = run_scan(regions=args.regions)
    except (BotoCoreError, ClientError) as exc:
        print(f"ghost-infra-scanner: could not start the scan: {describe_error(exc)}", file=sys.stderr)
        return 2
    report_json = json.dumps(report, indent=2)

    if args.output == "-":
        use_text = args.format == "text" or (args.format == "auto" and sys.stdout.isatty())
        print(format_text_report(report) if use_text else report_json)
    else:
        with open(args.output, "w") as f:
            f.write(report_json)

    if args.slack_webhook_url:
        send_slack_notification(args.slack_webhook_url, report)

    # Downsizing candidates are advice, not waste: they don't fail the build.
    if args.fail_on_findings and any(not is_downsizing(f) for f in report["findings"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
