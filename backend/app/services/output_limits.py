import os
import subprocess
import threading


def _configured_output_limit():
    try:
        value = int(os.getenv("CODEFORGE_MAX_OUTPUT_BYTES", "32768"))
    except ValueError as error:
        raise ValueError("CODEFORGE_MAX_OUTPUT_BYTES must be an integer.") from error
    if not 1024 <= value <= 1024 * 1024:
        raise ValueError("CODEFORGE_MAX_OUTPUT_BYTES must be between 1024 and 1048576.")
    return value


MAX_OUTPUT_BYTES = _configured_output_limit()


def limit_output(value):
    if not isinstance(value, str):
        return value
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= MAX_OUTPUT_BYTES:
        return value
    clipped = encoded[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")
    return clipped + "\n[output truncated]"


def run_bounded(command, timeout, cwd=None, env=None):
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    captured = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False}

    def drain(stream, name):
        while True:
            chunk = stream.read(8192)
            if not chunk:
                break
            if len(captured[name]) + len(chunk) > MAX_OUTPUT_BYTES:
                truncated[name] = True
            if len(chunk) >= MAX_OUTPUT_BYTES:
                captured[name] = bytearray(chunk[-MAX_OUTPUT_BYTES:])
                continue
            excess = len(captured[name]) + len(chunk) - MAX_OUTPUT_BYTES
            if excess > 0:
                del captured[name][:excess]
            captured[name].extend(chunk)

    readers = [
        threading.Thread(target=drain, args=(process.stdout, "stdout"), daemon=True),
        threading.Thread(target=drain, args=(process.stderr, "stderr"), daemon=True),
    ]
    for reader in readers:
        reader.start()

    try:
        return_code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        process.kill()
        process.wait()
        for reader in readers:
            reader.join()
        raise subprocess.TimeoutExpired(
            command,
            timeout,
            output=_captured_text(captured["stdout"], truncated["stdout"]).encode(),
            stderr=_captured_text(captured["stderr"], truncated["stderr"]).encode(),
        ) from error

    for reader in readers:
        reader.join()
    return subprocess.CompletedProcess(
        command,
        return_code,
        stdout=_captured_text(captured["stdout"], truncated["stdout"]),
        stderr=_captured_text(captured["stderr"], truncated["stderr"]),
    )


def _captured_text(output, truncated):
    text = bytes(output).decode("utf-8", errors="replace")
    return text + ("\n[output truncated]" if truncated else "")
