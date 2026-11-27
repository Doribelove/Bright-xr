[CmdletBinding()]
param(
    [Parameter(Mandatory)][ipaddress]$RobotAddress,
    [Parameter(Mandatory)][guid]$ExpectedInstanceId
)

$ErrorActionPreference = 'Stop'
if ($RobotAddress.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) {
    throw 'The field bridge requires an IPv4 address.'
}

function Read-LocalPage([string]$Url) {
    $request = [System.Net.HttpWebRequest]::Create($Url)
    $request.Proxy = $null
    $request.AllowAutoRedirect = $false
    $request.Timeout = 3500
    $request.ReadWriteTimeout = 3500
    $response = $request.GetResponse()
    try {
        if ([int]$response.StatusCode -ne 200) { throw "HTTP $([int]$response.StatusCode)" }
        $reader = [IO.StreamReader]::new($response.GetResponseStream())
        try { return $reader.ReadToEnd() } finally { $reader.Dispose() }
    } finally {
        $response.Dispose()
    }
}

$address = $RobotAddress.IPAddressToString
$portal = "http://${address}:9000"
$status = Read-LocalPage "$portal/api/status" | ConvertFrom-Json
if (!$status.InstanceID -or ([guid]$status.InstanceID) -ne $ExpectedInstanceId) {
    throw 'Portainer identity does not match the recorded station.'
}
$monitor = "http://$address/xr/config/ex001-cam3.html"
$page = Read-LocalPage $monitor
foreach ($topic in @('/x2robot_infer/inference_status', '/recorder/bag_record_status', '/camera_head_front/', '/camera1/', '/camera3/')) {
    if (!$page.Contains($topic)) { throw 'The EX001 three-camera monitor could not be verified.' }
}
[pscustomobject]@{ Ready = $true; Address = $address; MonitorUrl = $monitor }
