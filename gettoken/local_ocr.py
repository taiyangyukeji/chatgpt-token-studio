"""Offline Windows OCR. Screenshots and recognized mail never leave this computer."""
import asyncio
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile


class OcrUnavailable(Exception):
    pass


_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$storageType = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$decoderType = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$ocrType = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1
} | Select-Object -First 1
function AwaitResult($operation, $resultType) {
    $task = $asTask.MakeGenericMethod($resultType).Invoke($null, @($operation))
    $task.GetAwaiter().GetResult()
}
$stream = $null
$bitmap = $null
try {
    $file = AwaitResult ($storageType::GetFileFromPathAsync($env:GETTOKEN_OCR_IMAGE)) $storageType
    $stream = AwaitResult ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
    $decoder = AwaitResult ($decoderType::CreateAsync($stream)) $decoderType
    $bitmap = AwaitResult ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $engine = $ocrType::TryCreateFromUserProfileLanguages()
    if ($null -eq $engine) { throw 'OCR language unavailable' }
    $result = AwaitResult ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    @{text=$result.Text; lines=@($result.Lines | ForEach-Object { $_.Text })} | ConvertTo-Json -Compress
} catch {
    exit 2
} finally {
    if ($null -ne $bitmap) { $bitmap.Dispose() }
    if ($null -ne $stream) { $stream.Dispose() }
}
'''


async def recognize_image(png: bytes, *, timeout=20) -> dict:
    if os.name != "nt":
        raise OcrUnavailable("本机 OCR 需要 Windows。")
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
    with tempfile.TemporaryDirectory(prefix="gettoken-ocr-") as directory:
        path = Path(directory) / "mail.png"
        path.write_bytes(png)
        environment = dict(os.environ, GETTOKEN_OCR_IMAGE=str(path))
        try:
            process = await asyncio.create_subprocess_exec(
                str(executable), "-NoProfile", "-NonInteractive", "-EncodedCommand", command,
                env=environment, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError:
            raise OcrUnavailable("本机 OCR 无法启动。") from None
        try:
            output, _ = await asyncio.wait_for(process.communicate(), timeout)
        except BaseException:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.communicate()
            raise
        if process.returncode:
            raise OcrUnavailable("本机 OCR 组件或识别语言不可用。")
        try:
            result = json.loads(output.decode("utf-8-sig"))
            if not isinstance(result.get("text"), str) or not isinstance(result.get("lines"), list):
                raise ValueError
            return result
        except (ValueError, AttributeError):
            raise OcrUnavailable("本机 OCR 未返回有效结果。") from None
