# ghost-infra-scanner

Finds AWS resources that are allocated, billed, and doing absolutely nothing:
the unattached EBS volume from a test that never got cleaned up, the Elastic
IP nobody released, the NAT Gateway still running after the environment it
served was torn down, the snapshots and AMIs left behind by servers long gone. Posts a plain-language summary to Slack so you find out
before the invoice does.

No dashboard to log into, no agent to install, no standing access to your
AWS account. It's a script you can read top to bottom in five minutes, run on
a schedule via GitHub Actions, and point at your own Slack webhook.

## Why this exists

> "We found a stray NAT Gateway leaking $600/month."

That sentence shows up constantly on r/aws and r/devops. Native AWS tooling
either doesn't catch it (Cost Explorer tells you spend went up, not which
specific resource) or sits behind a paid Business/Enterprise Support plan
(Trusted Advisor's cost checks). The well-funded FinOps platforms (Vantage,
CloudZero, Zesty, …) are built, and priced, for companies spending tens of
thousands a month, not a five-person startup's $400 bill.

The goal is simple: flag anything that can keep existing, and keep billing,
after the thing it belonged to is gone. It starts with the common cases,
does them well, and gets out of your way.

## What it checks

| Check | What it flags |
|---|---|
| Unattached EBS volumes | Volumes in `available` state, not attached to any instance |
| Unassociated Elastic IPs | Allocated IPs with no `AssociationId` |
| Idle NAT Gateways | Gateways moving under 5 MB of traffic over the last 7 days |
| Orphaned EBS snapshots | Your snapshots whose source volume no longer exists and that no AMI of yours uses |
| Unused AMIs | Your AMIs older than 30 days that no instance runs and no launch template (default or latest version) points at |

Cost estimates are static, conservative, on-demand list prices (see
[`scanner/pricing.py`](scanner/pricing.py)), not pulled from the Cost
Explorer or Price List APIs, deliberately, so the scanner never needs
billing-related permissions. Treat the dollar figures as "ballpark," not an
invoice line item.

Snapshot costs use the source volume size, which is an upper bound:
snapshots are incremental, so the real bill is usually lower.

More checks (idle load balancers, unused RDS instances, old backups) are
natural next additions, see [Roadmap](#roadmap).

## Security model

This is the part that usually matters more than the feature list:

- **No standing access.** The scanner authenticates via [GitHub Actions OIDC](https://docs.github.com/en/actions/deployment/security-hardening-your-deployments/about-security-hardening-with-openid-connect): AWS issues short-lived, scoped credentials for the duration of a single workflow run. Nothing is stored, by you, by us (there is no "us" with access, this is just a script), or by GitHub beyond the run itself.
- **Read-only, enumerated permissions.** The IAM policy the scanner needs is eleven read-only `Describe`/`Get` actions, nothing else. See [`iam/scan-policy.json`](iam/scan-policy.json), it's short enough to read in full before you attach it.
- **Nothing leaves your infrastructure except what you choose to send.** The scan runs inside your own GitHub Actions runner, using your own AWS role, and posts to a Slack webhook URL *you* control. There's no third-party backend in this loop at all.
- **It's ~400 lines of Python.** Read [`scanner/checks/`](scanner/checks/) before you trust it. That's the point of it being open source rather than a SaaS you'd have to take on faith.

## Try it in two minutes

No IAM role, no Slack, no fork. If you already have AWS CLI credentials that can read EC2, run it straight from your terminal:

```bash
python3 -m venv /tmp/gis && /tmp/gis/bin/pip install -q git+https://github.com/smega/ghost-infra-scanner
AWS_PROFILE=your-profile /tmp/gis/bin/ghost-infra-scanner
```

You get a readable summary sorted by monthly cost:

```
Ghost infrastructure scan, account 123456789012 (17 regions scanned)

Found 2 idle resource(s), estimated $40.85/month ($490/year) wasted.

        $32.85/mo  Idle NAT Gateway  nat-0abc123def456  (eu-west-2)
                   NAT Gateway moved only 0.0 KB in the last 7 days, likely left behind after a teardown.
         $8.00/mo  Unattached EBS volume  vol-0123456789abcdef0  (eu-west-2)
                   Unattached gp3 volume (100 GB), not connected to any instance.
```

Every call it makes is a read-only `Describe`/`Get` ( the full list is in [`iam/scan-policy.json`](iam/scan-policy.json) ). If a permission is missing, it tells you which one and still runs the other checks. Add `--region eu-west-2` to scan only some regions, or `--format json` for the full report ( piping the output also gives you JSON, handy for `jq` ).

Found something and want a second pair of eyes on it? [Open an issue](https://github.com/smega/ghost-infra-scanner/issues) or get in touch via [smega.eu](https://smega.eu), happy to help make sense of the results.

## Run it daily with GitHub Actions

Once you've seen what it finds, schedule it so new ghosts show up in Slack before they show up on the invoice.

### 1. Create the IAM role (OIDC, read-only)

Set up a GitHub OIDC identity provider in your AWS account (one-time, [AWS docs here](https://docs.github.com/en/actions/deployment/security-hardening-your-deployments/configuring-openid-connect-in-amazon-web-services)), then create a role using:

- Trust policy: [`iam/trust-policy.json`](iam/trust-policy.json) (fill in your account ID, org, and repo)
- Permissions policy: [`iam/scan-policy.json`](iam/scan-policy.json) (use as-is)

GitHub's OIDC `sub` claim now embeds the numeric owner/repo IDs, not just the names, e.g. `repo:yourorg@123/yourrepo@456:ref:refs/heads/main` instead of the older `repo:yourorg/yourrepo:ref:refs/heads/main` shown in most tutorials. The template already uses `StringLike` with `*` wildcards around the IDs to match either format. If role assumption still fails, add a one-off debug step to your workflow to print the actual claims before assuming anything about the format:

```yaml
- uses: actions/github-script@v7
  with:
    script: |
      const idToken = await core.getIDToken('sts.amazonaws.com');
      console.log(JSON.stringify(JSON.parse(Buffer.from(idToken.split('.')[1], 'base64').toString()), null, 2));
```

### 2. Add two repo secrets

In your fork/repo's Settings → Secrets and variables → Actions:

- `AWS_SCAN_ROLE_ARN`: the role ARN from step 1
- `SLACK_WEBHOOK_URL`: an [incoming webhook URL](https://api.slack.com/messaging/webhooks) for the channel you want alerts in

### 3. Enable the workflow

[`.github/workflows/scan.yml`](.github/workflows/scan.yml) is already wired up to run daily at 07:00 UTC and on manual dispatch. Adjust the cron, commit, done.

## Example output

```json
{
  "account_id": "123456789012",
  "total_estimated_monthly_waste_usd": 40.85,
  "finding_count": 2,
  "findings": [
    {
      "resource_type": "nat_gateway",
      "resource_id": "nat-0abc123def456",
      "reason": "NAT Gateway moved only 0.0 KB in the last 7 days, likely left behind after a teardown.",
      "estimated_monthly_cost_usd": 32.85
    },
    {
      "resource_type": "ebs_volume",
      "resource_id": "vol-0123456789abcdef0",
      "reason": "Unattached gp3 volume (100 GB), not connected to any instance.",
      "estimated_monthly_cost_usd": 8.0
    }
  ]
}
```

That's the shape of `--format json` and of the `report.json` artifact the scheduled workflow uploads. Slack gets a condensed, human-readable version of the same thing.

## Roadmap

- [ ] Idle Application/Classic Load Balancers (zero healthy targets or zero requests)
- [ ] Unused RDS instances (no connections in N days)
- [ ] RDS and AWS Backup snapshots of resources that no longer exist
- [ ] Detached network interfaces, idle interface VPC endpoints
- [ ] AMIs referenced only by Auto Scaling launch configurations (currently not checked, so such AMIs may be flagged)
- [ ] GCP equivalent checks

## Contributing

Issues and PRs welcome, especially new checks. Each check is a single function with the signature `(ec2_client, cloudwatch_client, region) -> list[Finding]`; see [`scanner/checks/ebs.py`](scanner/checks/ebs.py) for the shortest example to copy from.

```bash
pip install -e . -r requirements-dev.txt
pytest
```

## License

MIT, see [`LICENSE`](LICENSE).
