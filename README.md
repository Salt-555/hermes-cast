# Hermes Cast

A sanitized public copy of the Cast plugin for Hermes Agent. Cast provides character, prop, settings, asset, and ComfyUI generation workflows through Hermes tools and the Desktop workspace.

## Requirements

- Hermes Agent with plugin support
- Studio Reel 0.2.0 or newer
- ComfyUI

## Configuration

Set the following environment variables for your installation:

- `CAST_COMFY_GATE`: ComfyUI submission endpoint
- `CAST_COMFY_READ`: ComfyUI read endpoint
- `CAST_DATA_ROOT`: writable directory for Cast data
- `CAST_SOURCE_DB`: Studio Reel source database, opened read-only
- `CAST_COMFY_ROOT`: ComfyUI root directory
- `CAST_COMFY_INPUT_DIR`: ComfyUI input directory
- `CAST_COMFY_OUTPUT_DIR`: ComfyUI output directory
- `CAST_STUDIO_REEL_DASHBOARD`: Studio Reel dashboard directory containing `workflow_adapters.py` and `comfy_client.py`
- `CAST_COMFY_SUBMIT_TIMEOUT`: submission timeout in seconds
- `CAST_JOB_TIMEOUT`: generation timeout in seconds

The public source uses portable local defaults and the reserved `comfy-ui.invalid` endpoint placeholder. Set your own endpoints and paths before use.

No credentials, runtime databases, generated media, or machine-specific configuration are included.

## Install

Copy this directory into your Hermes plugins directory as `cast`, then enable it with:

```bash
hermes plugins enable cast
```

Validate the plugin with:

```bash
hermes plugins validate /path/to/cast
```

## Tests

```bash
python -m pytest tests/test_cast.py
```
