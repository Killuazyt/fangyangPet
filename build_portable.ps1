# Run .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt first.
# The old .spec and previous portable edition are intentionally left untouched.
#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$root = (Get-Item -LiteralPath $PSScriptRoot).FullName
$python = Join-Path $root '.venv\Scripts\python.exe'
$name = 'fangyangPet-2.4.0'
$release = Join-Path $root 'release'
$target = Join-Path $release $name
$build = Join-Path $root 'build'
$run = Join-Path $build ('portable-2.4-' + [Guid]::NewGuid().ToString('N').Substring(0, 10))
$clips = @('notice','answer','coo','drowsy','flight','settle','ruffle')

function Assert-PortablePaths {
    foreach ($path in @($build, $run, $release, $target, "$target.zip")) {
        $full = [IO.Path]::GetFullPath($path)
        if (-not $full.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
            throw "Output path outside project: $full"
        }
        if (Test-Path -LiteralPath $full) {
            $item = Get-Item -LiteralPath $full -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Refusing to publish through a link: $full"
            }
        }
    }
    if ((Test-Path -LiteralPath (Join-Path $target 'config.json')) -or
        (Test-Path -LiteralPath (Join-Path $target 'config.json.queue'))) {
        throw "Existing release has a personal config.json. Move it to a safe place before rebuilding: $target"
    }
}

Assert-PortablePaths
foreach ($clip in $clips) {
    $sound = Join-Path $root "assets\sound\$clip.wav"
    if (-not (Test-Path -LiteralPath $sound -PathType Leaf)) { throw "Missing sound: $sound" }
}
foreach ($file in @($python, 'fangyangPet.py', 'gpu_rowlet\desktop.py', 'config.example.json',
                    'tools\windows_version.txt', 'tools\portable-guide.txt', 'assets\rowlet-2.1.ico',
                    'gpu_rowlet\rowlet_model.py', 'gpu_rowlet\motion.py',
                    'gpu_rowlet\activity.py', 'gpu_rowlet\quiet.py', 'gpu_rowlet\startup.py',
                    'tools\rowlet_run.py', 'gpu_rowlet\jobs.py', 'gpu_rowlet\idle.py',
                    'gpu_rowlet\launcher.py', 'gpu_rowlet\training_view.py',
                    'gpu_rowlet\win_activity.py', 'gpu_rowlet\win_audio.py',
                   'gpu_rowlet\win_notify.py','gpu_rowlet\win_theme.py','gpu_rowlet\theme.py',
                   'gpu_rowlet\idle_banner.py','assets\notification.png',
                    'gpu_rowlet\plan_editor.py','gpu_rowlet\plan_store.py','gpu_rowlet\training_queue.py',
                    'gpu_rowlet\visit.py','gpu_rowlet\dispatch.py','tools\queue_launch.py',
                    'gpu_rowlet\plans.py','gpu_rowlet\queue_view.py','gpu_rowlet\follow.py',
                    'gpu_rowlet\queue_log.py','gpu_rowlet\log_view.py',
                    'gpu_rowlet\bubble.py','gpu_rowlet\effects.py','gpu_rowlet\gallery.py',
                    'assets\meadow.png', 'assets\moonlit.png', 'assets\morning.png', 'assets\night.png', 'spritesheet.webp')) {
    if (-not [IO.Path]::IsPathRooted($file)) { $file = Join-Path $root $file }
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "Missing build input: $file" }
}

# Give each invocation a fresh PyInstaller work and dist directory. Never run
# its output cleanup against a copy of the app which may already be in use.
New-Item -ItemType Directory -Path $run -ErrorAction Stop | Out-Null
$dist = Join-Path $run 'dist'
$bundle = Join-Path $dist $name
$options = @(
    '--onedir', '--windowed', '--noupx', '--name', 'fangyangPet',
    '--workpath', (Join-Path $run 'work'), '--specpath', $run, '--distpath', $dist,
    '--icon', (Join-Path $root 'assets\rowlet-2.1.ico'),
    '--version-file', (Join-Path $root 'tools\windows_version.txt'),
    '--add-data', "$root\spritesheet.webp:.",
    '--add-data', "$root\assets\morning.png:assets",
    '--add-data', "$root\assets\night.png:assets",
    '--add-data', "$root\assets\meadow.png:assets",
    '--add-data', "$root\assets\moonlit.png:assets",
    '--add-data', "$root\assets\rowlet-2.1.ico:assets",
    '--add-data', "$root\assets\notification.png:assets",
    '--add-data', "$root\tools\rowlet_run.py:tools",
    '--add-data', "$root\tools\queue_launch.py:tools",
    '--collect-submodules', 'winrt',
    '--hidden-import', 'PySide6.QtSvg',
    '--hidden-import', 'keyring.backends.Windows', '--copy-metadata', 'keyring',
    '--hidden-import', 'paramiko', '--copy-metadata', 'paramiko',
    '--hidden-import', 'wave'
)
foreach ($clip in $clips) {
    $options += @('--add-data', "$root\assets\sound\$clip.wav:assets/sound")
}
$options += (Join-Path $root 'fangyangPet.py')
Push-Location -LiteralPath $root
try {
    & $python -m PyInstaller @options
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE." }
} finally {
    Pop-Location
}

Rename-Item -LiteralPath (Join-Path $dist 'fangyangPet') -NewName $name
Copy-Item -LiteralPath (Join-Path $root 'config.example.json') -Destination $bundle
Copy-Item -LiteralPath (Join-Path $root 'tools\rowlet_run.py') -Destination $bundle
$guide = [IO.File]::ReadAllText((Join-Path $root 'tools\portable-guide.txt'))
[IO.File]::WriteAllText((Join-Path $bundle 'README.txt'), $guide, [Text.UTF8Encoding]::new($true))
$demo = @('@echo off', 'start "" "%~dp0fangyangPet.exe" --mock')
Set-Content -LiteralPath (Join-Path $bundle 'demo.cmd') -Value $demo -Encoding Ascii
$gallery = @('@echo off', 'start "" "%~dp0fangyangPet.exe" --gallery')
Set-Content -LiteralPath (Join-Path $bundle 'gallery.cmd') -Value $gallery -Encoding Ascii
foreach ($file in @('fangyangPet.exe', 'gallery.cmd', 'demo.cmd', 'README.txt', 'rowlet_run.py', '_internal\spritesheet.webp',
                   '_internal\tools\rowlet_run.py','_internal\tools\queue_launch.py',
                   '_internal\assets\rowlet-2.1.ico', '_internal\assets\notification.png', '_internal\assets\morning.png', '_internal\assets\night.png',
                   '_internal\assets\meadow.png', '_internal\assets\moonlit.png', '_internal\PySide6\QtSvg.pyd')) {
    if (-not (Test-Path -LiteralPath (Join-Path $bundle $file) -PathType Leaf)) {
        throw "Incomplete portable build, missing $file"
    }
}
foreach ($clip in $clips) {
    $sourceSound = Join-Path $root "assets\sound\$clip.wav"
    $targetSound = Join-Path $bundle "_internal\assets\sound\$clip.wav"
    if ((Get-FileHash -LiteralPath $sourceSound).Hash -ne (Get-FileHash -LiteralPath $targetSound).Hash) {
        throw "Incorrect sound in portable build: $clip"
    }
}
$unexpected = Get-ChildItem -LiteralPath $bundle -Force -Recurse -File |
    Where-Object { $_.Name -eq 'config.json' -or $_.Extension -in '.md','.queue','.qtmp','.dat' }
if ($unexpected) { throw 'Unexpected config.json or Markdown file in staged package.' }

# Zip the pristine staging directory, never the user's live release folder.
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory(
    $bundle, "$bundle.zip", [IO.Compression.CompressionLevel]::Optimal, $true
)
Assert-PortablePaths
if (-not (Test-Path -LiteralPath $release)) {
    New-Item -ItemType Directory -Path $release | Out-Null
}
if (Test-Path -LiteralPath $target) {
    Move-Item -LiteralPath $target -Destination (Join-Path $run 'previous')
    Write-Output "Previous build preserved under $run\previous"
}
if (Test-Path -LiteralPath "$target.zip") {
    Move-Item -LiteralPath "$target.zip" -Destination (Join-Path $run 'previous.zip')
}
Move-Item -LiteralPath $bundle -Destination $target
Move-Item -LiteralPath "$bundle.zip" -Destination "$target.zip"
Write-Output "Ready: $target\fangyangPet.exe"
Write-Output "Archive: $target.zip"
