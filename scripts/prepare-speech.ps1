# 在 Windows x64 开发机上准备 Tauri 资源，安装后的应用只读取本地文件。
[CmdletBinding()]
param(
    [string] $ModelHost = 'https://huggingface.co',
    [string] $Registry = 'https://registry.npmjs.org',
    [switch] $ModelsOnly
)

$ErrorActionPreference = 'Stop'
$destination = Join-Path $PSScriptRoot '../src-tauri/speech'
$cache = Join-Path ([IO.Path]::GetTempPath()) 'speaking-practice-build'
New-Item -ItemType Directory -Force $destination, $cache | Out-Null

function Get-SpeechResource($Name, $Url, $Hash) {
    $file = Join-Path $cache $Name
    if ((Test-Path -LiteralPath $file) -and (Get-FileHash -LiteralPath $file).Hash -eq $Hash) {
        return $file
    }
    $part = "$file.part"
    Write-Host "下载 $Name"
    curl.exe --create-dirs -fLsS --retry 3 --connect-timeout 15 --max-time 900 -o $part $Url
    if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $part).Hash -ne $Hash) {
        throw "下载或 SHA-256 校验失败 $Name"
    }
    Move-Item -LiteralPath $part -Destination $file -Force
    return $file
}

function Install-SpeechResource($Name, $Url, $Hash) {
    $path = Join-Path $destination $Name
    New-Item -ItemType Directory -Force (Split-Path -Parent $path) | Out-Null
    if ((Test-Path -LiteralPath $path) -and (Get-FileHash -LiteralPath $path).Hash -eq $Hash) {
        return
    }
    Copy-Item -LiteralPath (Get-SpeechResource $Name $Url $Hash) -Destination $path -Force
}

function Install-LegacyRuntime {
    $nodeHash = '3331e1ffe19874215472217c5e94f5a0c6d8e18c4ac7111d3937aa0ad5e9b4a5'
    $node = Get-Command node.exe -ErrorAction SilentlyContinue
    if ($node -and (Get-FileHash $node.Source).Hash -eq $nodeHash) {
        Copy-Item -LiteralPath $node.Source -Destination $destination -Force
    } else {
        Install-SpeechResource 'node.exe' 'https://nodejs.org/dist/v24.15.0/win-x64/node.exe' $nodeHash
    }

    $packages = @{
        'sherpa-onnx-node' = 'e0628325cc947d874d8fa7e5bed53e350679e98f66b5258e84721507787ffa6a'
        'sherpa-onnx-win-x64' = '4a27ad3fd31649d91a56803cf7843769a57ad194f01bd403187d2b04df192762'
    }
    foreach ($name in $packages.Keys) {
        $archive = Get-SpeechResource "$name-1.12.36.tgz" "$Registry/$name/-/$name-1.12.36.tgz" $packages[$name]
        $folder = Join-Path $destination $name
        New-Item -ItemType Directory -Force $folder | Out-Null
        tar.exe -xf $archive -C $folder --strip-components 1
        if ($LASTEXITCODE -ne 0) { throw "解压失败 $name" }
    }
}
if (-not $ModelsOnly) { Install-LegacyRuntime }

Install-SpeechResource 'silero_vad.onnx' 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx' '9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6'
$whisper = "$ModelHost/csukuangfj/sherpa-onnx-whisper-base.en/resolve/59eea950fc76df2453efb57e6c0fd334548e8ffe"
Install-SpeechResource 'base.en-encoder.int8.onnx' "$whisper/base.en-encoder.int8.onnx" 'ef6b936f4c9b1d90a3b68634b60c4ed8576b26172b33c2535ec0e933c9edb823'
Install-SpeechResource 'base.en-decoder.int8.onnx' "$whisper/base.en-decoder.int8.onnx" 'f7162ad6db2dbef16cfaeaa7f945b9d7dd9c1b8d472f6aca82f2273d185e4d41'
Install-SpeechResource 'base.en-tokens.txt' "$whisper/base.en-tokens.txt" '306cd27f03c1a714eca7108e03d66b7dc042abe8c258b44c199a7ed9838dd930'

$kokoro = "$ModelHost/csukuangfj/kokoro-int8-multi-lang-v1_0/resolve/57adb37fc0e8d4bd430cfc1b8f8c2294945b9af2"
$voice = @{
    'model.int8.onnx' = '75635ea3b85a32d00094dcdd61a258aba87c160f7c264c304a7b3ae9d734195e'
    'voices.bin' = '1c5a5b983d3d50d8586d437a51f3faa2da7919ce76a013c081e65671a3447c29'
    'tokens.txt' = '6ebb6bb288f20f3ae8d004d3c2ca27697da27c037d75e81a60e2a6a663f95425'
    'espeak-ng-data/phondata' = '4e0288957874029a8c3c9f41a8f517ad4bf18127046decbdd4b9d1d6807ce3a3'
    'espeak-ng-data/phonindex' = '3ca7b8fa3b42624e4b0f152707e7a39245fce569aa99ea47c055d9e622fcf0c4'
    'espeak-ng-data/phontab' = '886f3fa402cb0ba73d483aa8ad000af47a6b7cc06293c75a97913fba68a530f6'
    'espeak-ng-data/intonations' = '3f8af65fd3eda9759a10f021d61361c120871f463515229c925995c7f90918cc'
    'espeak-ng-data/en_dict' = '71bd330ba8a2e3e8076e631508208ef49449d6147c17b7bd2b4b1e1468292e35'
    'espeak-ng-data/lang/gmw/en' = '4605d5330801de3641c6e366d15f129ea1f5ffbce8722642aba01ace07ab9c83'
    'espeak-ng-data/lang/gmw/en-US' = '41534c2a22df5dd4f1052ff9e1a33a3ea7bff5a26b5c02bdad5ba8ddb7524704'
}
foreach ($name in $voice.Keys) {
    Install-SpeechResource $name "$kokoro/$name" $voice[$name]
}

# 随程序保留第三方许可证、版权声明和对应源码地址。
$raw = 'https://raw.githubusercontent.com'
if (-not $ModelsOnly) {
    Install-SpeechResource 'licenses/Node.txt' "$raw/nodejs/node/v24.15.0/LICENSE" '4573185d56580da2b890ba34a85a409257640f1c5632eade4300137266194d18'
}
Install-SpeechResource 'licenses/Sherpa.txt' "$raw/k2-fsa/sherpa-onnx/v1.12.36/LICENSE" 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'
Install-SpeechResource 'licenses/Kokoro.txt' "$kokoro/LICENSE" 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'
Install-SpeechResource 'licenses/Silero.txt' "$raw/snakers4/silero-vad/caddb3b7ce1dee88a14d5621a0e9a8fdeb2c2c48/LICENSE" '2e63e9a38b6e8fc0c7bc37ce174caca1862870856c6daf5697cfb785e925520b'
Install-SpeechResource 'licenses/Whisper.txt' "$raw/openai/whisper/6e3be77e1a105e59086e3e21ff5f609fd6fa89a5/LICENSE" 'b5d65a59060e68c4ff940e1eddfa6f94b2d68fdf58ed7f4dd57721c997e35e9d'
Install-SpeechResource 'licenses/ONNXRuntime.txt' "$raw/microsoft/onnxruntime/v1.23.2/LICENSE" '2f07c72751aed99790b8a4869cf2311df85a860b22ded05fa22803587a48922c'
Install-SpeechResource 'licenses/ONNXRuntimeNotices.txt' "$raw/microsoft/onnxruntime/v1.23.2/ThirdPartyNotices.txt" 'e9e90971a8e75a9a8ac0c6412e29c1202d079998389915aa485f46c816c3b4cc'
Install-SpeechResource 'licenses/eSpeak.txt' "$raw/csukuangfj/espeak-ng/f6fed6c58b5e0998b8e68c6610125e2d07d595a7/COPYING" '8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903'
Install-SpeechResource 'licenses/Piper.txt' "$raw/csukuangfj/piper-phonemize/78a788e0b719013401572d70fef372e77bff8e43/LICENSE.md" '13746d509d74e55ea2265fbef204bb7cdbf84a8315b0207e988326cb54387028'
$sources = @'
Node.js v24.15.0 https://github.com/nodejs/node/tree/v24.15.0
sherpa-onnx 1.12.36 https://github.com/k2-fsa/sherpa-onnx/tree/v1.12.36
ONNX Runtime 1.23.2 https://github.com/microsoft/onnxruntime/tree/v1.23.2
eSpeak NG https://github.com/csukuangfj/espeak-ng/tree/f6fed6c58b5e0998b8e68c6610125e2d07d595a7
Piper phonemize https://github.com/csukuangfj/piper-phonemize/tree/78a788e0b719013401572d70fef372e77bff8e43
Silero VAD v4 https://github.com/snakers4/silero-vad
Whisper base.en INT8 https://huggingface.co/csukuangfj/sherpa-onnx-whisper-base.en
Kokoro v1.0 INT8 af_heart https://huggingface.co/csukuangfj/kokoro-int8-multi-lang-v1_0
'@
$sources.Replace("`r`n", "`n") | Set-Content -LiteralPath (Join-Path $destination 'licenses/Sources.txt') -Encoding utf8NoBOM
if (-not $ModelsOnly) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'speech-worker.cjs') -Destination $destination -Force
}
Write-Host "本地语音组件已就绪 $destination"
