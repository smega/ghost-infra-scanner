# ghost-infra-scanner

Finds AWS resources that are allocated, billed, and doing absolutely nothing:
the unattached EBS volume from a test that never got cleaned up, the Elastic
IP nobody released, the NAT Gateway still running after the environment it
served was torn down, the test database nobody has connected to in weeks, the
load balancer with nothing behind it, the snapshots and AMIs left behind by
servers long gone. Posts a plain-language summary to Slack so you find out
before the invoice does.

No dashboard to log into, no agent to install, no standing access to your
AWS account. It's a script you can read top to bottom in five minutes, run on
a schedule via GitHub Actions, and point at your own Slack webhook.

![ghost-infra-scanner finding an idle Elastic IP, an unattached EBS volume and an orphaned snapshot](docs/demo.png)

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
| Long-stopped EC2 instances | Instances stopped for 30+ days, still paying for their EBS volumes ( and Elastic IP, if any ) |
| Idle load balancers | ALBs and NLBs older than 7 days with no registered targets, or no requests / new connections in the last 7 days |
| Idle RDS databases | Available instances older than 7 days with zero connections over the last 7 days |
| Orphaned RDS snapshots | Snapshots whose source database no longer exists |

### Downsizing candidates

Reported in their own section and left out of the wasted total, because they are a judgement, not a fact:

| Check | What it flags |
|---|---|
| Oversized EC2 instances | With [AWS Compute Optimizer](https://aws.amazon.com/compute-optimizer/) enabled ( free, opt-in ): its over-provisioned recommendations. Without it: running 14+ days, average CPU under 5 % and peak under 20 % over 14 days, one size down in the same family. Burstable t-family and Spot instances are skipped. |

The CPU-only fallback can't see memory ( CloudWatch has no memory metric without the agent ), so check memory before resizing, and consider turning Compute Optimizer on. `--fail-on-findings` ignores downsizing candidates.

Cost estimates are static, conservative, on-demand list prices (see
[`scanner/pricing.py`](scanner/pricing.py)), not pulled from the Cost
Explorer or Price List APIs, deliberately, so the scanner never needs
billing-related permissions. Treat the dollar figures as "ballpark," not an
invoice line item.

Snapshot costs use the source volume size, which is an upper bound:
snapshots are incremental, so the real bill is usually lower.

RDS prices cover the common MySQL / PostgreSQL instance classes. For a class
not in the table the finding shows storage cost only and says so.

More checks are on the [Roadmap](#roadmap).

## Security model

This is the part that usually matters more than the feature list:

- **No standing access.** The scanner authenticates via [GitHub Actions OIDC](https://docs.github.com/en/actions/deployment/security-hardening-your-deployments/about-security-hardening-with-openid-connect): AWS issues short-lived, scoped credentials for the duration of a single workflow run. Nothing is stored, by you, by us (there is no "us" with access, this is just a script), or by GitHub beyond the run itself.
- **Read-only, enumerated permissions.** The IAM policy the scanner needs is seventeen read-only actions ( `Describe` and `Get` calls ), nothing else. See [`iam/scan-policy.json`](iam/scan-policy.json), it's short enough to read in full before you attach it.
- **Nothing leaves your infrastructure except what you choose to send.** The scan runs inside your own GitHub Actions runner, using your own AWS role, and posts to a Slack webhook URL *you* control. There's no third-party backend in this loop at all.
- **It's under 1,000 lines of Python.** Read [`scanner/checks/`](scanner/checks/) before you trust it. That's the point of it being open source rather than a SaaS you'd have to take on faith.

## Try it in two minutes

No IAM role, no Slack, no fork. If you already have AWS CLI credentials that can read EC2, run it straight from your terminal:

```bash
python3 -m venv /tmp/gis && /tmp/gis/bin/pip install -q git+https://github.com/smega/ghost-infra-scanner
AWS_PROFILE=your-profile /tmp/gis/bin/ghost-infra-scanner
```

You get a readable summary sorted by monthly cost, like the one at the top of this page ( a real run against a test account, with the account ID swapped for AWS's documentation example ).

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

- [x] Idle Application / Network Load Balancers ( no targets or no traffic )
- [x] Unused RDS instances ( no connections in 7 days )
- [x] RDS snapshots of databases that no longer exist
- [x] Long-stopped EC2 instances
- [x] Oversized EC2 instances ( Compute Optimizer, or a conservative CPU fallback )
- [ ] Oversized RDS instances
- [ ] Aurora cluster snapshots and AWS Backup recovery points of resources that no longer exist
- [ ] Idle Classic Load Balancers
- [ ] CloudWatch log groups of deleted Lambda functions, log groups that never expire
- [ ] EKS clusters with no nodes
- [ ] Detached network interfaces, idle interface VPC endpoints
- [ ] AMIs referenced only by Auto Scaling launch configurations (currently not checked, so such AMIs may be flagged)
- [ ] GCP equivalent checks

## Related

- [Three AWS resources quietly costing you money, and a small script to find them](https://smega.eu/blog/aws-resources-quietly-costing-money/): the blog post this scanner started from.
- [Turning off non-prod at night: what it saved and what it broke](https://smega.eu/blog/turning-off-non-prod-at-night/): the other half of non-prod waste, the hours nobody uses.
- [prices.smega.eu](https://prices.smega.eu): the same VM sizes compared across 16 cloud providers, list prices collected daily. Useful when the question is not "what is idle" but "what should this cost".

## Contributing

Issues and PRs welcome, especially new checks. Each check is a single function with the signature `(ec2_client, cloudwatch_client, region) -> list[Finding]`; a check that needs another AWS service adds a keyword argument named after it ( `rds_client=None`, `elbv2_client=None` ) and the runner passes that client in; see [`scanner/checks/ebs.py`](scanner/checks/ebs.py) for the shortest example to copy from.

```bash
pip install -e . -r requirements-dev.txt
pytest
```

## License

MIT, see [`LICENSE`](LICENSE).
