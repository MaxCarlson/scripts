<#
.SYNOPSIS
    Preview or reversibly register the dedicated LLMD toast AppUserModelID shortcut.
.DESCRIPTION
    The default is a read-only preview. Apply creates only a per-user Start Menu
    shortcut; remove deletes it only when the target and arguments match this
    helper's managed values. The existing notification helper scheduled task
    remains the sole long-running service.
#>
param(
    [switch]$Apply,
    [switch]$Remove,
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$appId = 'MaxCarlson.LLMD.AgentNotifications'
$shortcutPath = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\LLMD Agent Notifications.lnk'
$targetPath = (Get-Command powershell.exe -ErrorAction Stop).Source
$arguments = '-NoProfile -WindowStyle Hidden -Command "exit 0"'

function Write-Plan([hashtable]$Plan) {
    if ($Json) { $Plan | ConvertTo-Json -Depth 5 -Compress }
    else { $Plan | Format-List | Out-String | Write-Host }
}

function Initialize-ShortcutInterop {
    $source = @'
namespace LLMDShortcut {
  using System;
  using System.Runtime.InteropServices;
  [StructLayout(LayoutKind.Sequential)] public struct PropertyKey { public Guid fmtid; public uint pid; }
  [StructLayout(LayoutKind.Explicit)] public struct PropVariant { [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr pwszVal; }
  [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  public interface IPropertyStore {
    [PreserveSig] int GetCount(out uint cProps);
    [PreserveSig] int GetAt(uint iProp, out PropertyKey pkey);
    [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant pv);
    [PreserveSig] int SetValue(ref PropertyKey key, ref PropVariant pv);
    [PreserveSig] int Commit();
  }
  [ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  public interface IShellLinkW {
    [PreserveSig] int GetPath(System.Text.StringBuilder path, int cch, IntPtr data, uint flags);
    [PreserveSig] int GetIDList(out IntPtr pidl);
    [PreserveSig] int SetIDList(IntPtr pidl);
    [PreserveSig] int GetDescription(System.Text.StringBuilder name, int cch);
    [PreserveSig] int SetDescription(string name);
    [PreserveSig] int GetWorkingDirectory(System.Text.StringBuilder dir, int cch);
    [PreserveSig] int SetWorkingDirectory(string dir);
    [PreserveSig] int GetArguments(System.Text.StringBuilder args, int cch);
    [PreserveSig] int SetArguments(string args);
    [PreserveSig] int GetHotkey(out short hotkey);
    [PreserveSig] int SetHotkey(short hotkey);
    [PreserveSig] int GetShowCmd(out int showCmd);
    [PreserveSig] int SetShowCmd(int showCmd);
    [PreserveSig] int GetIconLocation(System.Text.StringBuilder iconPath, int cch, out int iconIndex);
    [PreserveSig] int SetIconLocation(string iconPath, int iconIndex);
    [PreserveSig] int SetRelativePath(string path, uint reserved);
    [PreserveSig] int Resolve(IntPtr hwnd, uint flags);
    [PreserveSig] int SetPath(string path);
  }
  [ComImport, Guid("0000010B-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  public interface IPersistFile {
    [PreserveSig] int GetClassID(out Guid classId);
    [PreserveSig] int IsDirty();
    [PreserveSig] int Load(string fileName, uint mode);
    [PreserveSig] int Save(string fileName, [MarshalAs(UnmanagedType.Bool)] bool remember);
    [PreserveSig] int SaveCompleted(string fileName);
    [PreserveSig] int GetCurFile(out IntPtr fileName);
  }
  public static class ShellPropertyStore {
    [DllImport("ole32.dll", PreserveSig = true)]
    private static extern int PropVariantClear(ref PropVariant variant);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = true)]
    public static extern int SHGetPropertyStoreFromParsingName(
      string path, IntPtr bindContext, int flags, ref Guid iid, out IPropertyStore propertyStore);
    public static void CreateShortcut(string path, string target, string args, string description, string appId) {
      Type shellLinkType = Type.GetTypeFromCLSID(new Guid("00021401-0000-0000-C000-000000000046"), true);
      object instance = Activator.CreateInstance(shellLinkType);
      IShellLinkW shellLink = (IShellLinkW)instance;
      IPropertyStore store = (IPropertyStore)instance;
      IPersistFile persistFile = (IPersistFile)instance;
      IntPtr value = IntPtr.Zero;
      try {
        Marshal.ThrowExceptionForHR(shellLink.SetPath(target));
        Marshal.ThrowExceptionForHR(shellLink.SetArguments(args));
        Marshal.ThrowExceptionForHR(shellLink.SetDescription(description));
        value = Marshal.StringToCoTaskMemUni(appId);
        PropertyKey key = new PropertyKey();
        key.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");
        key.pid = 5;
        PropVariant variant = new PropVariant();
        variant.vt = 31;
        variant.pwszVal = value;
        Marshal.ThrowExceptionForHR(store.SetValue(ref key, ref variant));
        Marshal.ThrowExceptionForHR(store.Commit());
        Marshal.ThrowExceptionForHR(persistFile.Save(path, true));
      } finally {
        if (value != IntPtr.Zero) Marshal.FreeCoTaskMem(value);
        if (Marshal.IsComObject(instance)) Marshal.ReleaseComObject(instance);
      }
    }
    public static string GetAppUserModelId(string path) {
      Guid iid = new Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99");
      IPropertyStore store;
      Marshal.ThrowExceptionForHR(SHGetPropertyStoreFromParsingName(path, IntPtr.Zero, 2, ref iid, out store));
      try {
        PropertyKey key = new PropertyKey();
        key.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");
        key.pid = 5;
        uint count;
        Marshal.ThrowExceptionForHR(store.GetCount(out count));
        PropVariant variant = new PropVariant();
        Marshal.ThrowExceptionForHR(store.GetValue(ref key, out variant));
        if (variant.vt != 31) throw new InvalidOperationException("Shortcut AppUserModelID has PROPVARIANT type " + variant.vt + " and property count " + count + ".");
        string appId = Marshal.PtrToStringUni(variant.pwszVal);
        Marshal.ThrowExceptionForHR(PropVariantClear(ref variant));
        return appId;
      } finally {
        if (store != null && Marshal.IsComObject(store)) Marshal.ReleaseComObject(store);
      }
    }
  }
}
'@
    if (-not ('LLMDShortcut.IPropertyStore' -as [type])) {
        Add-Type -TypeDefinition $source | Out-Null
    }
}

if ($Remove) {
    $plan = @{ action = 'remove'; applied = $false; shortcut = $shortcutPath; app_id = $appId }
    if (Test-Path -LiteralPath $shortcutPath) {
        $existing = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcutPath)
        if ($existing.TargetPath -ne $targetPath -or $existing.Arguments -ne $arguments) {
            throw "Refusing to remove a shortcut with unrelated target or arguments: $shortcutPath"
        }
        Initialize-ShortcutInterop
        $existingAppId = [LLMDShortcut.ShellPropertyStore]::GetAppUserModelId($shortcutPath)
        if ($existingAppId -ne $appId) {
            throw "Refusing to remove a shortcut with unrelated AppUserModelID: $shortcutPath"
        }
        if ($Apply) {
            Remove-Item -LiteralPath $shortcutPath
            $plan.applied = $true
        }
    } else {
        $plan.status = 'not_present'
    }
    Write-Plan $plan
    exit 0
}

$plan = @{
    action = 'register'
    applied = $false
    shortcut = $shortcutPath
    target = $targetPath
    arguments = $arguments
    app_id = $appId
    requires_existing_helper_task = $true
}
if (Test-Path -LiteralPath $shortcutPath) {
    throw "Refusing to overwrite an existing shortcut: $shortcutPath"
}
if ($Apply) {
    Initialize-ShortcutInterop
    $null = New-Item -ItemType Directory -Path (Split-Path -Parent $shortcutPath) -Force
    [LLMDShortcut.ShellPropertyStore]::CreateShortcut(
        $shortcutPath, $targetPath, $arguments,
        'Registers the LLMD Agent Notifications identity for Windows notifications.', $appId
    )
    $plan.applied = $true
}
Write-Plan $plan
