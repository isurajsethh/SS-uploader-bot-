import base64
from pathlib import Path
import struct
import httpx
from pywidevine.cdm import Cdm
from pywidevine.device import Device
from pywidevine.pssh import PSSH
from app.download.base import L1OnlyDrmError, TokenExpiredError, is_token_expired_response
from app.utils.log import get_logger


def extract_pssh_from_init_mp4(init_bytes: bytes) -> str | None:
    """Scan MP4 boxes for a Widevine 'pssh' box and return base64 PSSH string."""
    widevine_sys_id = bytes.fromhex("edef8ba979d64acea3c827dcd51d21ed")
    pos = 0
    total = len(init_bytes)
    while pos + 8 <= total:
        size, box_type = struct.unpack(">I4s", init_bytes[pos : pos + 8])
        if size < 8 or pos + size > total:
            break
        if box_type == b"pssh" and size >= 32:
            sys_id = init_bytes[pos + 12 : pos + 28]
            if sys_id == widevine_sys_id:
                return base64.b64encode(init_bytes[pos : pos + size]).decode("ascii")
        pos += size
    return None


def parse_pssh_kids(pssh_b64: str) -> list[str]:
    """Parse KIDs from base64 PSSH using pywidevine."""
    pssh_obj = PSSH(pssh_b64)
    return [str(k).replace("-", "").lower() for k in pssh_obj.key_ids]


async def acquire_widevine_keys(
    pssh_b64: str,
    license_url: str,
    wvd_path: Path,
    headers: dict[str, str],
    keys_txt_path: Path,
    timeout: float = 30.0,
    job_id: str | None = None,
) -> list[tuple[str, str]]:
    """Run full pywidevine CDM session, request license, parse keys, write keys.txt."""
    log = get_logger("ss_uploader.drm", job_id=job_id)
    if not wvd_path.exists():
        raise FileNotFoundError(f"Widevine CDM .wvd file missing at {wvd_path}")

    device = Device.load(wvd_path)
    cdm = Cdm.from_device(device)
    session_id = cdm.open()

    try:
        pssh = PSSH(pssh_b64)
        challenge = cdm.get_license_challenge(session_id, pssh)

        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.post(
                license_url,
                content=challenge,
                headers={**headers, "Content-Type": "application/octet-stream"},
            )

        body_text = ""
        try:
            body_text = resp.text[:500]
        except Exception:
            body_text = ""

        if is_token_expired_response(resp.status_code, resp.headers.get("content-type", ""), body_text):
            raise TokenExpiredError(f"License endpoint returned {resp.status_code}")

        if resp.status_code == 400 and ("hdcp" in body_text.lower() or "l1" in body_text.lower()):
            raise L1OnlyDrmError(f"Hardware L1/HDCP required by license server: {body_text[:160]}")

        resp.raise_for_status()
        cdm.parse_license(session_id, resp.content)

        pairs: list[tuple[str, str]] = []
        for key in cdm.get_keys(session_id):
            if key.type == "CONTENT":
                kid_hex = key.kid.hex if hasattr(key.kid, "hex") else str(key.kid).replace("-", "")
                key_hex = key.key.hex() if isinstance(key.key, (bytes, bytearray)) else str(key.key)
                pairs.append((kid_hex.lower(), key_hex.lower()))

        if not pairs:
            raise L1OnlyDrmError("License returned empty CONTENT keys (likely L1-only stream)")

        keys_txt_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"{kid}:{k}" for kid, k in pairs]
        keys_txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        log.info(f"Acquired {len(pairs)} Widevine content key(s)")
        return pairs
    finally:
        cdm.close(session_id)


def write_l1_android_frida_guide(output_md: Path, title: str, url: str) -> Path:
    """Generate Android + Frida CDM extraction runbook when L1-only is detected."""
    output_md.parent.mkdir(parents=True, exist_ok=True)
    content = f"""# Widevine L1 / HDCP Notice — {title}

This stream rejected software L3 CDM keys (HTTP 400 HDCP/L1 or empty key set).

- **Asset Title:** {title}
- **Manifest URL:** `{url}`

## Android + Frida CDM Dump Steps
1. Enable USB debugging on your Android device and connect via `adb devices`.
2. Push `frida-server` matching your device ABI (`arm64`) to `/data/local/tmp/frida-server` and run it as root.
3. Run `dumper` (`python3 dump_keys.py`) while playing the purchased lecture inside the official Android app.
4. Package `client_id.bin` and `private_key.pem` into `.wvd`:
   ```bash
   pywidevine create-device -k private_key.pem -c client_id.bin -t ANDROID -l 3 -o device.wvd
   ```
5. Place `device.wvd` at `WVD_PATH` and run `/retry`.
"""
    output_md.write_text(content, encoding="utf-8")
    return output_md
