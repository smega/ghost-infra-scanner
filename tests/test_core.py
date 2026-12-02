import boto3
from moto import mock_aws

from scanner import core
from scanner.core import describe_error, run_scan


def test_describe_error_names_the_missing_permission():
    message = (
        "An error occurred (UnauthorizedOperation) when calling the DescribeImages operation: "
        "User: arn:aws:iam::1:user/x is not authorized to perform: ec2:DescribeImages because no identity-based policy"
    )

    assert describe_error(Exception(message)) == "missing IAM permission ec2:DescribeImages (see iam/scan-policy.json)"


@mock_aws
def test_one_failing_check_keeps_the_other_findings(monkeypatch):
    region = "us-east-1"
    boto3.client("ec2", region_name=region).create_volume(Size=20, AvailabilityZone=f"{region}a", VolumeType="gp3")

    def broken_check(ec2, cloudwatch, region):
        raise RuntimeError("boom")

    monkeypatch.setattr(core, "ALL_CHECKS", [core.ALL_CHECKS[0], broken_check])
    report = run_scan(regions=[region])

    assert report["finding_count"] == 1
    assert report["regions_scanned"] == [region]
    assert report["errors"] == [{"region": region, "check": "broken_check", "error": "boom"}]
