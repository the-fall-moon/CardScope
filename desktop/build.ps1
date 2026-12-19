# Build from Windows PowerShell or PowerShell 7 using the .NET Framework compiler.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
$version = '1.0.4370.26'
$checksum = '1C0DACAC84B70109B3FD42F90C53A0BA942ABC3A87590D7A4E0CCD86E4A06CF4'
$build = New-Item -Path .build -ItemType Directory -Force
$archive = Join-Path $build "webview2.$version.zip"
$sdk = Join-Path $build webview2
if (-not (Test-Path -LiteralPath $archive)) {
    $source = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg"
    Invoke-WebRequest -Uri $source -OutFile $archive -UseBasicParsing
}
if ((Get-FileHash -LiteralPath $archive).Hash -ne $checksum) { throw 'WebView2 package checksum mismatch' }
Expand-Archive -LiteralPath $archive -DestinationPath $sdk -Force
$files = 'lib/net462/Microsoft.Web.WebView2.Core.dll',
         'lib/net462/Microsoft.Web.WebView2.WinForms.dll',
         'runtimes/win-x64/native/WebView2Loader.dll'
foreach ($file in $files) {
    $source = Join-Path $sdk $file
    $signature = Get-AuthenticodeSignature -LiteralPath $source
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notlike 'CN=Microsoft Corporation,*') {
        throw "Invalid signature for $file"
    }
    Copy-Item -LiteralPath $source -Destination . -Force
}
# Keep bundled licensing in sync with the pinned SDK without rewriting tracked files.
foreach ($name in 'LICENSE', 'NOTICE') {
    $sdkText = (Get-Content -LiteralPath "$sdk/$name.txt" -Encoding UTF8) | ForEach-Object { $_.TrimEnd() }
    $repoText = Get-Content -LiteralPath "desktop/WebView2-$name.txt" -Encoding UTF8
    if (($sdkText -join "`n").TrimEnd() -cne ($repoText -join "`n").TrimEnd()) {
        throw "Update the bundled WebView2 $name for this SDK version"
    }
}

$compiler = "$env:windir\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$options = @('/nologo','/codepage:65001','/platform:x64','/target:winexe','/optimize+',
    '/win32manifest:desktop\app.manifest','/win32icon:desktop\CardScope.ico',
    '/reference:Microsoft.Web.WebView2.Core.dll','/reference:Microsoft.Web.WebView2.WinForms.dll')
& $compiler @options /out:CardScope.exe desktop\CardScope.cs
if ($LASTEXITCODE) { throw 'CardScope build failed' }
