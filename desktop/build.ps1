# Build the native window and embedded collector from pinned distributions.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
& python -B desktop\pack.py
if ($LASTEXITCODE) { throw 'Unable to build the Python payload' }

$fx = "$env:windir\Microsoft.NET\Framework64\v4.0.30319"
$compiler = Join-Path $fx 'csc.exe'
$options = @('/nologo', '/codepage:65001', '/target:winexe', '/platform:x64', '/optimize+',
    '/win32manifest:desktop\app.manifest', '/win32icon:desktop\CardScope.ico',
    '/resource:.build\runtime.zip,runtime.zip', '/resource:desktop\Window.xaml,Window.xaml',
    "/reference:$fx\WPF\PresentationCore.dll", "/reference:$fx\WPF\PresentationFramework.dll",
    "/reference:$fx\WPF\WindowsBase.dll", '/reference:System.Xaml.dll',
    '/reference:System.IO.Compression.dll', '/reference:System.IO.Compression.FileSystem.dll',
    '/reference:System.Web.Extensions.dll')
$sources = @('desktop\CardScope.cs', 'desktop\Collector.cs', 'desktop\Models.cs', 'desktop\Details.cs')
& $compiler @options /out:CardScope.exe @sources
if ($LASTEXITCODE) { throw 'CardScope build failed' }
Get-FileHash -LiteralPath .\CardScope.exe -Algorithm SHA256
