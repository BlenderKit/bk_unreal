<div align="center">
  <img src="/Content/Python/bk_unreal/data/icons/blendkit_logo.png" alt="Logo" width="100" height="100"/>
  <h3 align="center">Blendkit for Unreal Engine</h3>

  Asset search, download and drag&drop directly inside Unreal Engine 5.6.

  ![GitHub Downloads (all assets, all releases)](https://img.shields.io/github/downloads/blenderkit/bk_unreal/total?color=blue)
  ![GitHub Downloads (all assets, latest release)](https://img.shields.io/github/downloads/blenderkit/bk_unreal/latest/total?color=blue)
  [![GitHub Release](https://img.shields.io/github/v/release/blenderkit/bk_unreal?color=green)](https://github.com/BlenderKit/bk_unreal/releases/latest)
  [![Project license](https://img.shields.io/github/license/blenderkit/bk_unreal.svg?color=orange)](LICENSE)
  </br>
  ![GitHub commit activity](https://img.shields.io/github/commit-activity/y/blenderkit/bk_unreal?color=blue)
  ![GitHub branch check runs](https://img.shields.io/github/check-runs/blenderkit/bk_unreal/main?color=green)

</div>

> **Status:** early scaffold / **pre-alpha**. This repository is a fresh port of
> the Blendkit Blender add-on and the [Maya plugin (`bk_maya`)](../bk_maya) to
> Unreal Engine's editor Python API. The plumbing (plugin discovery, menu,
> native Slate UI, Go-client integration, dev tooling) is in place; the asset
> bar UI is intentionally minimal and grows from here. Automated releases are
> published to [GitHub Releases](https://github.com/BlenderKit/bk_unreal/releases):
> every merge to `main` produces a rolling **Alpha** prerelease, and `master`
> (or the manual *Run workflow* button) produces a regular release with Windows
> x64, macOS ARM64, and Linux x64 ZIPs. Copy the `Blendkit/` folder into your
> project's `Plugins/` directory and compile the native module for your Unreal
> Engine version before opening the editor. You can still build
> locally with `python dev.py build`.

## About

The plugin connects Unreal Engine to the [Blendkit service](https://www.blendkit.com/)
— search the library, browse thumbnails, and (soon) drag&drop assets straight
into the level. It reuses the same account / Full plan as the Blender add-on.

It is built on:

- **Unreal Engine** editor Python API (Python 3.11), `unreal.ToolMenus` for
  menus, and native **Slate** asset-browser and settings tabs. There is no Qt,
  PySide6, or Shiboken dependency. The C++ module is tested locally on UE 5.8.
- The shared Go **`blendkit-client`** for search, auth, thumbnails and
  downloads (embedded as the `bk_client` git submodule).
- **360 HDRI environments:** drag an HDRI into the level to download its
  equirectangular `.hdr` or `.exr` image into the global `hdrs` cache and create
  a Sky Light. No Blender or USD conversion is needed. Unreal stores the
  environment as a long-lat `TextureCube` under `/Game/Blendkit/HDRIs`; the
  original remains a 360 image, not six cube-face images. This supplies ambient
  lighting and reflections, not a visible sky backdrop. Dropping another HDRI
  swaps the image on the Blendkit Sky Light already in the level instead of
  adding a second one; other lights are left unchanged. Save the level to
  retain the Sky Light. Rebuild the
  native module after updating to obtain the HDR/EXR importer.
- Vendored `requests` / `packaging` and their dependencies under
  [Content/Python/bk_unreal/lib](Content/Python/bk_unreal/lib) (git-ignored,
  populated by `python dev.py vendor`).

The shared Client controls the API server and usage-data opt-out. Unreal mirrors
these settings from Client reports without writing them back.

## Repository layout

```
Blendkit.uplugin                     Unreal plugin descriptor (repo root = plugin root)
bk_client/                             Go `blendkit-client` (git submodule, shared with the Blender add-on)
Content/Python/
  init_unreal.py                       UE auto-run entry point → bootstrap + register
  bk_unreal/                           the Python package
    _version.py                        single source of truth for the version
    unreal_plugin.py                   register()/unregister(): logging + ToolMenus
    api/client.py                      direct Blendkit REST calls (OAuth, profile)
    core/                              engine-agnostic logic (no `unreal` import)
      global_vars.py  log.py  prefs.py
      client_lib.py                    Go-client spawn / port discovery / search / report poll
      search.py                        query construction
      editor_thread.py                 Qt-free Slate callback dispatch
      report.py                        bug-report environment info + prefilled GitHub issue URLs
    ui_native/                         Python glue for native asset, settings and report windows
    bk_proxor/                         mesh-preview submodule (.prx / .prxc), shared with bk_maya
    lib/                               lightweight vendored dependencies (git-ignored)
dev.py                                 vendor / build / stamp tasks
.vscode/unreal_plugin.py               junction + Python-path registration for live dev
.vscode/{settings,launch,extensions}.json, pdm_setup_project.{bat,sh}
tests/                                 pure-Python tests (no Unreal/Qt needed)
```

## Getting started (developers)

```powershell
# 1. clone with submodules (bk_client)
git clone --recursive https://github.com/BlenderKit/bk_unreal.git
cd bk_unreal

# 2. one-shot setup: venv + dev tools + vendor dependencies + pre-commit
#    (VS Code: Run and Debug ▸ "Run Project Setup", or:)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"   # or: pdm install --group dev
python dev.py vendor
pre-commit install

# 3. run the tests
python -m pytest
```

### Live-code testing inside Unreal

Two mechanisms (use either or both) point a real UE project at this working copy
so your edits are live. Both run through `.vscode/unreal_plugin.py`, and both are
available as VS Code launch configs (they prompt for the `.uproject` path):

1. **Junction (real plugin):** links this repo into
   `<Project>/Plugins/Blendkit`, so Unreal loads it as a plugin.

   ```powershell
   python .vscode/unreal_plugin.py junction --project "D:/UE/MyGame/MyGame.uproject"
   ```

2. **Python path (no install):** adds `Content/Python` to the project's
   `Config/DefaultEngine.ini` `AdditionalPaths` and enables Developer Mode.

   ```powershell
   python .vscode/unreal_plugin.py pythonpath --project "D:/UE/MyGame/MyGame.uproject"
   ```

Restart the editor. Unreal runs `Content/Python/init_unreal.py`, which builds the
**Blendkit** menu. **Blendkit ▸ Open Asset Bar** opens the native asset tab;
**Blendkit ▸ Settings** opens native settings and browser login. Both require
the compiled `BlendkitViewport` module; Python-path registration alone does not
provide the native UI. **Blendkit ▸ Report a Bug / Request a Feature...** shows
the plugin/Unreal/OS versions and opens a prefilled GitHub issue
(`.github/ISSUE_TEMPLATE/report-prefilled.yaml`); without the native module it
opens the prefilled issue directly in the browser.

### Account, level assets and usage

These work like the Blender add-on and share its account:

- **Login.** **Blendkit ▸ Account** has **Log In**, **Sign Up** (opens the
  registration page, then continues to the same browser login) and **Log Out**.
  If Blender is already logged in on this machine, its login is picked up
  automatically from `~/blenderkit_data/config/preferences.json`. Logging out
  in any Blendkit app logs this one out too.
- **Bookmarks.** When logged in, the asset bar's bookmarks are your account's,
  the same as in Blender and Maya; toggling one updates the account. Logged out,
  bookmarks stay local, as before.
- **Collections.** The asset bar's **Collections** tab lists asset collections
  (all, your own with *My assets only*, or bookmarked with *Bookmarked only*).
  Click one to browse and place its assets; **◀ Collections** goes back.
- **Assets in the level.** Placed USD stage actors and HDRI Sky Lights are tagged
  with the asset's ids, type and resolution (`blendkit`,
  `blendkit_asset_base_id:…`, `blendkit_asset_id:…`, `blendkit_asset_type:…`,
  `blendkit_resolution:…`). Placing an asset that is already in the level at the
  same resolution reuses its converted USD file instead of downloading and
  converting it again. Conversions made by an older exporter (no or an older
  `<stem>.export.json` stamp) are converted again instead of reused.
- **Change resolution.** Select a placed Blendkit actor and choose
  **Blendkit ▸ Assets in the Level ▸ Change Resolution of Selected Asset**; the
  file is downloaded at that resolution and the actor's root layer is switched to
  it.
- **Usage reports.** When a level is saved, the Blendkit assets it contains
  (hidden actors excluded) are reported in the Blender format so creators are
  credited. An unchanged level is reported at most once an hour. The shared
  Client's usage-data opt-out turns this off.
- **Errors.** A failed download or import names the step it failed in.
- **Client.** The Client is started with the global directory, proxy, CA
  certificates, SSL setting and `--software Unreal`. Polling slows down when
  idle, and the plugin unsubscribes from the Client when the editor closes.
  There is no native field for the proxy yet: set `proxy_which` (`SYSTEM`, `ENVIRONMENT`,
  `NONE` or `CUSTOM`), `proxy_address` and `trusted_ca_certs` in
  `bk_unreal_prefs.json` in the global directory.

Categories, your own ratings, comments and "I didn't use this" feedback are not
in the Unreal UI yet; they need native Slate work.

> During dev, re-run logic without restarting the editor with Unreal's Python
> console:
> ```python
> import importlib, bk_unreal.unreal_plugin as p
> p.unregister(); importlib.reload(p); p.register()
> ```

Placement traces use native Unreal collision queries with explicit Python
outputs, avoiding opaque `HitResult` structs. A blocking hit supplies the
surface position and normal; a miss falls back to the Z=0 ground plane.
The preview and imported asset align their local up axis to the hit normal.
Mouse-wheel rotation spins around that normal, and pivot correction keeps the
asset's bottom-center at the hit point, including on slopes and walls.
Targets without query collision are not picked by this path.
Changes to the native trace signature require rebuilding `BlendkitViewport`
and restarting Unreal; reloading Python alone cannot update the native binding.
After editing the placement backend, reload its modules in the Unreal Python
console when no drag is active:

```python
import importlib
from bk_unreal.core import placement_transform, usd_import, viewport_ue
importlib.reload(placement_transform)
importlib.reload(viewport_ue)
importlib.reload(usd_import)
```

To undo: `python .vscode/unreal_plugin.py remove --project "..."` (or
`unpythonpath`).

### Building the native `BlendkitViewport` module

The C++ module under [Source/BlendkitViewport](Source/BlendkitViewport) is built
against a local test project. The VS Code task **"Build BlendkitViewport (test
project, UE 5.8)"** and the matching *Launch test project* configs read two
variables that point at that project (kept out of git so each developer sets
their own):

- `BK_TEST_UPROJECT` — absolute path to your test `.uproject`.
- `BK_TEST_UPROJECT_TARGET` — the editor target name, i.e. your project name +
  `Editor` (e.g. `c_59Editor`).

Set them in [.env](.env) (already wired to `python.envFile`) for the Python
tooling, **and** export them in the environment VS Code inherits so the build
task's `${env:...}` substitution resolves — the simplest is `~/.zshenv` on
macOS/Linux or a User environment variable on Windows. Restart VS Code after
setting them:

```sh
# ~/.zshenv (macOS/Linux)
export BK_TEST_UPROJECT="/path/to/MyGame/MyGame.uproject"
export BK_TEST_UPROJECT_TARGET="MyGameEditor"
```

Close the editor before running the build task (Live Coding locks the module);
for a quick in-editor hot-reload use **Ctrl+Alt+F11** instead.

The **Launch test project** configurations run without a native debugger and
stream Unreal logs to the integrated terminal. On Windows these commands use
PowerShell. Use **Debug test project (Windows, C++)** (or its **skip build**
variant) only when you need native breakpoints. Native debugging can leave
Unreal suspended during shutdown after its window closes, delaying the end of
the VS Code debug session. If this happens, use VS Code's **Stop** button after
saving your work; this terminates the debugged process rather than completing
a graceful shutdown.

> The build task passes `-NoUBA`. Because the plugin is junctioned/symlinked
> into the project, Unreal Build Accelerator writes object files to the real
> repo path but links them from the junction path, failing with `no such file
> or directory` on the `.o` files. Disabling UBA sidesteps that aliasing.

## Building a distributable

```powershell
python dev.py build          # dev channel  -> out/Blendkit-0.1.<stamp>.zip
python dev.py build --channel alpha
python dev.py build --channel stable
```

The zip contains the plugin under a top-level `Blendkit/` folder; drop it into
a project's `Plugins/` directory.

GitHub releases contain three platform variants with a shared version. Qt
packages left over from older local builds are excluded automatically. The
release workflow packages C++ source, not precompiled Unreal modules.

Enable **Blendkit**, **Python Editor Script Plugin**, **Editor Scripting Utilities**,
and **USD Importer** for model imports. Configure Blender 5.0 or newer in
**Blendkit ▸ Settings**. Blender is external and is not included in the ZIP.

### Normal maps

Model imports explicitly select USD's `mtlx` render context, preserving the
MaterialX normal/bump chain rather than using the simpler Preview Surface
fallback. Exports use `normal_map_target: "unreal"`: Unreal automatically samples
normal textures as signed vectors, so the export adapts those samples back to
encoded values for any existing source-graph arithmetic, then decodes once into
signed DirectX tangent-space normals. Source textures are not modified.

The USD stores `blendkit:normal:*` custom data on normal shaders and textures:
`sourceConvention`, `inputConvention`, `outputConvention`, and `decoding` where
applicable. Blender Normal Map inputs expect OpenGL. The original texture
convention is `unknown` unless explicitly declared on the Blender image with
`image["blendkit_normal_convention"] = "opengl"` or `"directx"`; pixels and file
names are not used to guess it. This declaration records provenance and does not
add another flip to a source graph that may already compensate the texture.

The universal USD Preview Surface fallback records its own native
`UsdUVTexture.inputs:scale`, `inputs:bias`, and `inputs:sourceColorSpace = "raw"`.
Existing decode values (including a negative green scale) are preserved.
Metadata alone does not change rendering. Other USD/MaterialX consumers should
export with `normal_map_target: "preserve"`; the `"unreal"` graph intentionally
adapts Unreal's importer, not the standard MaterialX normalmap implementation.
Unreal exports use a separate `_unreal.usd` cache name so older cached exports
are not reused. Material names ending in numbers gain a `_Material` suffix to
avoid Unreal's MaterialX cache stripping their numeric suffix. Existing normal
and bump inputs are combined with a normalized whiteout blend because Unreal's
standard bump expansion discards the incoming base normal.

After changing the bundled export recipe, rebuild the client with
`python dev.py client` and restart both the client and the editor, then re-import
the model. Restarting only the editor may reuse an older running client.

## The `bk_client` and `bk_proxor` submodules

Two Blendkit repos are embedded as git submodules, matching `bk_maya`:

- **`bk_client/`** — the Go `blendkit-client`, shared with the Blender add-on.
- **`Content/Python/bk_unreal/bk_proxor/`** — the `.prx` / `.prxc` mesh-preview
  library, shared with `bk_maya`.

They are already wired into `.gitmodules`. After cloning, pull their contents:

```powershell
git submodule update --init --recursive
```

`python dev.py build` (and the junction/pythonpath dev commands) build the local
unsigned client from the `bk_client` submodule into `client/vX.Y.Z/`, the layout
[core/client_lib.py](Content/Python/bk_unreal/core/client_lib.py) scans at runtime.

## Quality

| Check      | Local                              |
|------------|------------------------------------|
| Lint       | `ruff check .`                     |
| Format     | `ruff format --check .`            |
| Docstrings | `pydoclint .`                      |
| Security   | `bandit -c _bandit.yaml -r .`      |
| Tests      | `python -m pytest`                 |

All are wired as [pre-commit](https://pre-commit.com) hooks — see
[.pre-commit-config.yaml](.pre-commit-config.yaml).
