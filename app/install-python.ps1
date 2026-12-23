# Instaleaza Python de pe python.org, doar pentru utilizatorul curent (fara drepturi de administrator).
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$version = '3.13.11'
$file = Join-Path $env:TEMP "python-$version-$PID.exe"
try {
    Invoke-WebRequest "https://www.python.org/ftp/python/$version/python-$version-amd64.exe" -OutFile $file -UseBasicParsing
    $sign = Get-AuthenticodeSignature $file
    if ($sign.Status -ne 'Valid' -or $sign.SignerCertificate.Subject -notlike '*Python Software Foundation*') {
        throw 'Fisierul descarcat nu are semnatura Python Software Foundation.'
    }
    $p = Start-Process $file '/quiet InstallAllUsers=0 PrependPath=0 Include_test=0 Include_doc=0 Shortcuts=0' -Wait -PassThru
    if ($p.ExitCode -notin 0, 3010) { throw "Instalarea Python s-a oprit cu codul $($p.ExitCode)." }
} catch {
    Write-Host $_.Exception.Message
    exit 1
} finally {
    Remove-Item $file -ErrorAction SilentlyContinue
}
