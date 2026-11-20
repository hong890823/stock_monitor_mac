#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AppKit 菜单项安全替换工具。"""

from __future__ import annotations

import rumps


def replace_menu_item_title(item, title):
    """Update a menu item's title in place; only replace when AppKit refuses.

    旧实现每次无条件新建原生项并 remove/insert：标题未变也替换，菜单展开
    期间还会删掉当前项；rumps 的 `_ns_to_py_and_callback` 注册表又不清理，
    每 15 秒刷新会持续泄漏。原地 setTitle_ 保留 callback/submenu/注册表。
    """
    text = str(title)
    native_item = getattr(item, "_menuitem", None)
    if native_item is None:
        item.title = text
        return item
    if str(getattr(item, "title", "")) == text:
        return item
    try:
        native_item.setTitle_(text)
        return item
    except Exception:
        pass

    replacement = rumps.MenuItem(
        str(title),
        callback=getattr(item, "callback", None),
        key=getattr(item, "key", None),
        icon=getattr(item, "icon", None),
        template=getattr(item, "_template", False),
    )
    menu = native_item.menu() if hasattr(native_item, "menu") else None
    if menu is not None:
        for index in range(menu.numberOfItems()):
            if menu.itemAtIndex_(index) is native_item:
                # 清理 rumps 的回调注册表，避免旧原生项被永久持有。
                try:
                    from AppKit import NSApp
                    NSApp._ns_to_py_and_callback.pop(native_item, None)
                except Exception:
                    pass
                menu.removeItemAtIndex_(index)
                menu.insertItem_atIndex_(replacement._menuitem, index)
                break
    # 容器项（callback=None、靠子菜单开门，如「📦 持仓信息」）必须把旧子菜单搬过来：
    # 不搬的话新原生项既无 action 也无 submenu，AppKit autoenablesItems 直接置灰、
    # 悬停也拉不出子菜单（2026-10-22 用户实盘反馈「持仓信息」被置灰）。
    # setSubmenu_ 会顺带把 action 设回 submenuAction:，项恢复可点开。
    old_submenu = native_item.submenu() if hasattr(native_item, "submenu") else None
    if old_submenu is not None:
        replacement._menuitem.setSubmenu_(old_submenu)
    item._menuitem = replacement._menuitem
    return item
