"""Exercise a cancel-only dialog through a restricted Windows Installer handle."""

import ctypes as c
import os
import sys
import threading
import time
import uuid
from ctypes import wintypes
from pathlib import Path

msi = c.WinDLL("msi")
user = c.WinDLL("user32")
title = "Engram-" + uuid.uuid4().hex


def check(code):
    if code:
        raise c.WinError(code)


def build(path):
    # No files, custom actions, execution sequence or registration operations.
    db = c.c_uint()
    check(msi.MsiOpenDatabaseW(str(path), c.c_void_p(3), c.byref(db)))

    def sql(statement):
        view = c.c_uint()
        check(msi.MsiDatabaseOpenViewW(db, statement, c.byref(view)))
        try:
            check(msi.MsiViewExecute(view, 0))
        finally:
            msi.MsiCloseHandle(view)

    try:
        summary = c.c_uint()
        check(msi.MsiGetSummaryInformationW(db, None, 5, c.byref(summary)))
        try:
            for field, value in [(7, "Intel;1033"), (9, guid()), (14, 200), (15, 0)]:
                string = isinstance(value, str)
                check(msi.MsiSummaryInfoSetPropertyW(
                    summary, field, 30 if string else 3, 0 if string else value,
                    None, value if string else None,
                ))
            check(msi.MsiSummaryInfoPersist(summary))
        finally:
            msi.MsiCloseHandle(summary)
        sql("CREATE TABLE `Property` (`Property` CHAR(72) NOT NULL, "
            "`Value` CHAR(0) NOT NULL LOCALIZABLE PRIMARY KEY `Property`)")
        for name, value in [("ProductCode", guid()), ("ProductName", title),
                            ("ProductVersion", "1.0.0"), ("ProductLanguage", "1033"),
                            ("Manufacturer", "Engram tests")]:
            sql(f"INSERT INTO `Property` (`Property`, `Value`) VALUES ('{name}', '{value}')")
        sql("CREATE TABLE `Dialog` (`Dialog` CHAR(72) NOT NULL, "
            "`HCentering` SHORT NOT NULL, `VCentering` SHORT NOT NULL, "
            "`Width` SHORT NOT NULL, `Height` SHORT NOT NULL, `Attributes` LONG, "
            "`Title` CHAR(128) LOCALIZABLE, `Control_First` CHAR(50) NOT NULL, "
            "`Control_Default` CHAR(50), `Control_Cancel` CHAR(50) PRIMARY KEY `Dialog`)")
        sql("CREATE TABLE `Control` (`Dialog_` CHAR(72) NOT NULL, `Control` CHAR(50) NOT NULL, "
            "`Type` CHAR(20) NOT NULL, `X` SHORT NOT NULL, `Y` SHORT NOT NULL, "
            "`Width` SHORT NOT NULL, `Height` SHORT NOT NULL, `Attributes` LONG, "
            "`Property` CHAR(72), `Text` CHAR(0) LOCALIZABLE, `Control_Next` CHAR(50), "
            "`Help` CHAR(50) LOCALIZABLE PRIMARY KEY `Dialog_`, `Control`)")
        sql("CREATE TABLE `ControlEvent` (`Dialog_` CHAR(72) NOT NULL, "
            "`Control_` CHAR(50) NOT NULL, `Event` CHAR(50) NOT NULL, "
            "`Argument` CHAR(255) NOT NULL, `Condition` CHAR(255), `Ordering` SHORT "
            "PRIMARY KEY `Dialog_`, `Control_`, `Event`, `Argument`, `Condition`)")
        sql("INSERT INTO `Dialog` (`Dialog`,`HCentering`,`VCentering`,`Width`,`Height`,"
            "`Attributes`,`Title`,`Control_First`,`Control_Default`,`Control_Cancel`) "
            f"VALUES ('Review',50,50,160,80,3,'{title}','Cancel','Cancel','Cancel')")
        sql("INSERT INTO `Control` (`Dialog_`,`Control`,`Type`,`X`,`Y`,`Width`,`Height`,"
            "`Attributes`,`Text`,`Control_Next`) VALUES "
            "('Review','Cancel','PushButton',45,30,70,18,3,'Cancel fixture','Cancel')")
        sql("INSERT INTO `ControlEvent` (`Dialog_`,`Control_`,`Event`,`Argument`,"
            "`Condition`,`Ordering`) VALUES ('Review','Cancel','EndDialog','Exit','1',1)")
        check(msi.MsiDatabaseCommit(db))
    finally:
        msi.MsiCloseHandle(db)


def guid():
    return "{" + str(uuid.uuid4()).upper() + "}"


def cancel(sent):
    # MSI can decorate window titles. Restrict interaction to the fixture process
    # and the unique caption of its only button.
    callback = c.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    seen = set()

    @callback
    def inspect(handle, child):
        hwnd = wintypes.HWND(handle)
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, c.byref(pid))
        if pid.value != os.getpid():
            return True
        text = c.create_unicode_buffer(256)
        kind = c.create_unicode_buffer(64)
        user.GetWindowTextW(hwnd, text, len(text))
        user.GetClassNameW(hwnd, kind, len(kind))
        seen.add((kind.value, text.value))
        if child and text.value == "Cancel fixture" and user.IsWindowEnabled(hwnd):
            if user.PostMessageW(hwnd, 0xF5, 0, 0):  # BM_CLICK
                sent.set()
                return False
        if not child:
            user.EnumChildWindows(hwnd, inspect, 1)
        return True

    for _ in range(200):
        user.EnumWindows(inspect, 0)
        if sent.is_set():
            return
        time.sleep(0.05)
    print("Fixture windows:", sorted(seen), file=sys.stderr, flush=True)
    os._exit(2)


if __name__ == "__main__":
    path = Path.cwd() / "dialog.msi"
    print("Building dialog", file=sys.stderr, flush=True)
    build(path)
    package = c.c_uint()
    msi.MsiSetInternalUI(5, None)
    # MSIOPENPACKAGEFLAGS_IGNOREMACHINESTATE restricts the session to UI-safe actions.
    print("Opening restricted package", file=sys.stderr, flush=True)
    check(msi.MsiOpenPackageExW(str(path), 1, c.byref(package)))
    try:
        sent = threading.Event()
        threading.Thread(target=cancel, args=(sent,), daemon=True).start()
        print("Showing dialog", file=sys.stderr, flush=True)
        result = msi.MsiDoActionW(package, "Review")
        if not sent.wait(1):
            raise RuntimeError(f"Dialog not observed, action returned {result}")
        print(result)
    finally:
        msi.MsiCloseHandle(package)
