param([switch] $CheckRegions)

$ErrorActionPreference = 'Stop'
function Invoke-ReadOnlyAws {
    param([string[]] $Arguments)
    $output = & aws @Arguments --profile aws-cis-personal --no-cli-pager --output json
    if ($LASTEXITCODE -ne 0) {
        throw "AWS preflight read failed ($($Arguments[0]) $($Arguments[1])); check IAM or reauthenticate SSO."
    }
    return ($output -join "`n" | ConvertFrom-Json)
}

$identity = Invoke-ReadOnlyAws -Arguments @('sts', 'get-caller-identity')
if ($identity.Arn -notmatch '^arn:aws:sts::[0-9]{12}:assumed-role/AWSReservedSSO_') {
    throw 'Expected an IAM Identity Center assumed role for aws-cis-personal.'
}
[pscustomobject]@{ Type = 'IAM Identity Center'; AccountSuffix = $identity.Account.Substring(8); UTC = [DateTime]::UtcNow.ToString('o') }
if (-not $CheckRegions) { return }

foreach ($region in @('ap-southeast-1', 'ap-south-1', 'ap-northeast-1')) {
    $regionInfo = Invoke-ReadOnlyAws -Arguments @('ec2', 'describe-regions', '--region', $region, '--region-names', $region)
    $quota = Invoke-ReadOnlyAws -Arguments @('service-quotas', 'get-service-quota', '--region', $region,
        '--service-code', 'ec2', '--quota-code', 'L-1216C47A')
    $types = Invoke-ReadOnlyAws -Arguments @('ec2', 'describe-instance-type-offerings', '--region', $region,
        '--location-type', 'region', '--filters', 'Name=instance-type,Values=t3.medium,t3.large')
    [pscustomobject]@{
        Region = $region
        OptIn = $regionInfo.Regions[0].OptInStatus
        AppliedStandardVcpu = $quota.Quota.Value
        Offerings = ($types.InstanceTypeOfferings.InstanceType -join ',')
        UTC = [DateTime]::UtcNow.ToString('o')
    }
}

