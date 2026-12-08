"""Blendkit Unreal plugin registration.

Called by ``Content/Python/init_unreal.py`` at editor startup. Configures
logging and adds a **Blendkit** menu with native Slate asset and settings tabs.

All Unreal API access is deferred and guarded so importing this module outside
the editor (e.g. in the test suite) never fails.
"""

from __future__ import annotations

import logging

from ._version import get_version
from .core import log as bk_log

log = logging.getLogger(__name__)

MENU_NAME = "LevelEditor.MainMenu.Blendkit"
MENU_LABEL = "Blendkit"
_registered = False


def _open_asset_bar_impl() -> None:
    """Open the native Slate asset browser."""
    try:
        from .ui_native import asset_bar_native
    except Exception as exc:
        log.error("Failed to import native asset bar UI: %s", exc)
        return
    asset_bar_native.open_native_asset_bar()


def _open_settings_impl() -> None:
    """Open the native Slate preferences tab."""
    try:
        from .ui_native import settings
    except Exception as exc:
        log.error("Failed to import settings UI: %s", exc)
        return
    settings.open_settings()


def _open_report_impl() -> None:
    """Open the bug report / feature request window."""
    try:
        from .ui_native import report
    except Exception as exc:
        log.error("Failed to import report UI: %s", exc)
        return
    report.open_report_window()


def _login_impl(*, signup: bool = False) -> None:
    """Start the browser login (or sign-up) without blocking the editor."""
    from .core import auth

    auth.login_async(
        lambda ok: log.info("Blendkit login %s.", "succeeded" if ok else "did not complete"), signup=signup
    )


def _logout_impl() -> None:
    from .core import auth

    auth.logout()


def _change_resolution_impl(resolution: str) -> None:
    """Swap another texture resolution into the selected Blendkit actor."""
    from .ui_native import scene_actions

    scene_actions.change_selected_resolution(resolution)


def _add_python_entry(menu, section: str, name: str, label: str, tooltip: str, command: str) -> None:
    import unreal

    entry = unreal.ToolMenuEntry(name=name, type=unreal.MultiBlockType.MENU_ENTRY)
    entry.set_label(label)
    entry.set_tool_tip(tooltip)
    entry.set_string_command(unreal.ToolMenuStringCommandType.PYTHON, "", command)
    menu.add_menu_entry(section, entry)


def _register_menu() -> None:
    import unreal

    menus = unreal.ToolMenus.get()
    main_menu = menus.find_menu("LevelEditor.MainMenu")
    if main_menu is None:
        log.warning("LevelEditor.MainMenu not found; skipping menu registration.")
        return

    main_menu.add_sub_menu(
        owner="Blendkit",
        section_name="",
        name="Blendkit",
        label=MENU_LABEL,
        tool_tip="Blendkit asset browser",
    )

    bk_menu = menus.extend_menu(MENU_NAME)

    entry = unreal.ToolMenuEntry(
        name="Blendkit.OpenAssetBar",
        type=unreal.MultiBlockType.MENU_ENTRY,
    )
    entry.set_label("Open Asset Bar")
    entry.set_tool_tip("Search and browse Blendkit assets")
    # Route the click back into this module via a one-line Python command.
    entry.set_string_command(
        unreal.ToolMenuStringCommandType.PYTHON,
        "",
        "from bk_unreal import unreal_plugin as _p; _p._open_asset_bar_impl()",
    )
    bk_menu.add_menu_entry("Actions", entry)

    settings_entry = unreal.ToolMenuEntry(
        name="Blendkit.OpenSettings",
        type=unreal.MultiBlockType.MENU_ENTRY,
    )
    settings_entry.set_label("Settings")
    settings_entry.set_tool_tip("Edit Blendkit preferences")
    settings_entry.set_string_command(
        unreal.ToolMenuStringCommandType.PYTHON,
        "",
        "from bk_unreal import unreal_plugin as _p; _p._open_settings_impl()",
    )
    bk_menu.add_menu_entry("Actions", settings_entry)

    bk_menu.add_section("Account", "Account")
    run = "from bk_unreal import unreal_plugin as _p; _p."
    _add_python_entry(
        bk_menu,
        "Account",
        "Blendkit.LogIn",
        "Log In...",
        "Log in to Blendkit in the web browser",
        run + "_login_impl()",
    )
    _add_python_entry(
        bk_menu,
        "Account",
        "Blendkit.SignUp",
        "Sign Up...",
        "Create a Blendkit account in the web browser, then log in",
        run + "_login_impl(signup=True)",
    )
    _add_python_entry(bk_menu, "Account", "Blendkit.LogOut", "Log Out", "Log out of Blendkit", run + "_logout_impl()")

    bk_menu.add_section("Assets", "Assets in the Level")
    resolution_menu = bk_menu.add_sub_menu(
        "Blendkit",
        "Assets",
        "ChangeResolution",
        "Change Resolution of Selected Asset",
        "Swap in another texture resolution",
    )
    from .ui_native.scene_actions import RESOLUTIONS

    for value, label in RESOLUTIONS:
        _add_python_entry(
            resolution_menu,
            "",
            f"Blendkit.Resolution.{value}",
            label,
            f"Download the {label} version of the selected Blendkit asset and swap it in",
            run + f"_change_resolution_impl({value!r})",
        )

    bk_menu.add_section("Help", "Help")
    report_entry = unreal.ToolMenuEntry(
        name="Blendkit.ReportProblem",
        type=unreal.MultiBlockType.MENU_ENTRY,
    )
    report_entry.set_label("Report a Bug / Request a Feature...")
    report_entry.set_tool_tip(
        "Open a GitHub issue prefilled with Blendkit and Unreal versions, operating system and other details"
    )
    report_entry.set_string_command(
        unreal.ToolMenuStringCommandType.PYTHON,
        "",
        "from bk_unreal import unreal_plugin as _p; _p._open_report_impl()",
    )
    bk_menu.add_menu_entry("Help", report_entry)
    menus.refresh_all_widgets()


def register() -> None:
    """Configure logging and build the editor menu (idempotent)."""
    global _registered
    if _registered:
        return

    bk_log.configure_loggers()
    log.info("Blendkit for Unreal v%s starting…", get_version())

    try:
        _register_menu()
    except Exception as exc:
        log.error("Menu registration failed: %s", exc)

    try:
        from .core import client_lib

        client_lib.warm_up()
    except Exception as exc:
        log.debug("Client warm-up skipped: %s", exc)

    try:
        from .core import scene_assets

        scene_assets.register_callbacks()
    except Exception as exc:
        log.warning("Level-save usage reports unavailable: %s", exc)

    try:
        from .core import editor_thread
        from .ui_native import asset_bar_native, settings

        editor_thread.install()
        asset_bar_native.install()
        settings.install()
        from .core.prefs import prefs

        if prefs.show_on_start:
            # Deferred to a Slate tick so the tab manager is ready.
            editor_thread.run_on_editor_thread(asset_bar_native.open_native_asset_bar)
    except Exception as exc:
        log.error("Native UI initialization failed: %s. Rebuild the BlendkitViewport module.", exc)

    _registered = True
    log.info("Blendkit for Unreal registered.")


def unregister() -> None:
    """Tear down menus, native bindings and editor callbacks."""
    global _registered
    try:
        import unreal

        menus = unreal.ToolMenus.get()
        menus.unregister_owner_by_name("Blendkit")
        menus.refresh_all_widgets()
    except Exception as exc:
        log.debug("Menu unregister skipped: %s", exc)

    try:
        from .core import client_lib, scene_assets

        scene_assets.unregister_callbacks()
        client_lib.unsubscribe()
    except Exception:
        log.debug("Client unsubscribe skipped", exc_info=True)

    try:
        from .core import editor_thread
        from .ui_native import asset_bar_native, settings

        settings.shutdown()
        asset_bar_native.shutdown()
        editor_thread.shutdown()
    except Exception:
        log.exception("Native UI teardown failed")

    _registered = False
