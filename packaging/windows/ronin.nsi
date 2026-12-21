; NSIS 3 installer script for RoninAssistant (Windows x64, self-contained, zero LOCALAPPDATA)
; License: MIT (project) / NSIS zlib-bzip2 (commercial-safe).
; Built by packaging/windows/build.py:
;   makensis /DVERSION=1.0.0 /DSTAGE=... /DOUT=... /DICON=... packaging/windows/ronin.nsi

Unicode True
ManifestDPIAware true
RequestExecutionLevel user
SetCompressor /SOLID lzma
SetCompressorDictSize 64

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "Sections.nsh"
!include "x64.nsh"

!ifndef VERSION
  !error "VERSION define is required (e.g. /DVERSION=1.0.0)"
!endif
!ifndef STAGE
  !error "STAGE define is required"
!endif
!ifndef OUT
  !error "OUT define is required"
!endif
!ifndef ICON
  !define ICON "${STAGE}\ronin.ico"
!endif

!define APP_NAME "RoninAssistant"
!define APP_PUBLISHER "RoninAssistant"
!define APP_EXE "RoninAssistant.exe"
!define RUN_KEY "Software\Microsoft\Windows\CurrentVersion\Run"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\RoninAssistant"
!define WEBVIEW2_GUID "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

Name "${APP_NAME}"
OutFile "${OUT}"
InstallDir "C:\${APP_NAME}"
InstallDirRegKey HKCU "${UNINSTALL_KEY}" "InstallLocation"
BrandingText "${APP_NAME} ${VERSION}"
ShowInstDetails nevershow
ShowUninstDetails nevershow

!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_ABORTWARNING
!define MUI_COMPONENTSPAGE_NODESC
!define MUI_WELCOMEPAGE_TITLE "Install ${APP_NAME} ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "Local-first AI workspace assistant with long-term memory, AI Council, background tasks, and offline podcasts.$\r$\n$\r$\nThis installation is completely self-contained: Python and all dependencies are bundled. No administrator rights or AppData folder are required.$\r$\n$\r$\nAll user data stays inside the folder you choose (for example, C:\RoninAssistant or E:\App\RoninAssistant) and is preserved across upgrades."
!define MUI_DIRECTORYPAGE_TEXT_TOP "Choose the folder in which to install ${APP_NAME}. All databases, models, and settings are stored inside this folder without using AppData. Any writable drive works (for example, C:\RoninAssistant or E:\App\RoninAssistant)."
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${APP_NAME}"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE DirLeave
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=${LANG_ENGLISH} "ProductName" "${APP_NAME}"
VIAddVersionKey /LANG=${LANG_ENGLISH} "FileDescription" "${APP_NAME} Installer (Windows x64)"
VIAddVersionKey /LANG=${LANG_ENGLISH} "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=${LANG_ENGLISH} "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=${LANG_ENGLISH} "CompanyName" "${APP_PUBLISHER}"
VIAddVersionKey /LANG=${LANG_ENGLISH} "LegalCopyright" "${APP_PUBLISHER}"

; ---------- Helper macros ----------
!macro CHECK_NONASCII PATH
  StrCpy $R9 0
  System::Call 'kernel32::WideCharToMultiByte(i 20127, i 0, w "${PATH}", i -1, p 0, i 0, p 0, *i 0 R9) i .R8'
!macroend

!macro STOP_RUNNING_APP ROOT_DIR USE_PLUGINS_COPY
  ${If} ${FileExists} "${ROOT_DIR}\python\python.exe"
    ${If} "${USE_PLUGINS_COPY}" == "1"
      InitPluginsDir
      File "/oname=$PLUGINSDIR\stop_app.py" "${STAGE}\app\packaging\windows\stop_app.py"
      nsExec::Exec '"${ROOT_DIR}\python\python.exe" -B -X utf8 "$PLUGINSDIR\stop_app.py" --root "${ROOT_DIR}"'
      Pop $0
    ${ElseIf} ${FileExists} "${ROOT_DIR}\app\packaging\windows\stop_app.py"
      nsExec::Exec '"${ROOT_DIR}\python\python.exe" -B -X utf8 "${ROOT_DIR}\app\packaging\windows\stop_app.py" --root "${ROOT_DIR}"'
      Pop $0
    ${EndIf}
    Sleep 400
  ${EndIf}
!macroend

; Check if $R0 starts with protected prefix $R1 (case-insensitive). Sets $R2 = 1 if protected.
Function CheckProtectedPrefix
  StrCpy $R2 0
  StrCmp $R1 "" done
  StrLen $R3 $R1
  StrCpy $R4 $R0 $R3
  StrCmp $R4 $R1 0 done
    StrCpy $R2 1
  done:
FunctionEnd

; Verify nearest existing parent of $R0 is writable. Sets $R2 = 1 if writable, 0 otherwise.
Function CheckDirWritable
  StrCpy $R2 0
  StrCpy $R3 $R0
  find_existing:
    StrCmp $R3 "" done
    IfFileExists "$R3\*.*" test_write
    ${GetParent} $R3 $R4
    StrCmp $R4 $R3 done
    StrCpy $R3 $R4
    Goto find_existing

  test_write:
    ClearErrors
    FileOpen $R5 "$R3\.ronin_write_probe.tmp" w
    ${IfNot} ${Errors}
      FileWrite $R5 "ok"
      FileClose $R5
      Delete "$R3\.ronin_write_probe.tmp"
      StrCpy $R2 1
    ${EndIf}
  done:
FunctionEnd

Function DirLeave
  ; Normalize with trailing backslash for prefix checks
  StrCpy $R0 "$INSTDIR"
  StrCpy $R5 $R0 1 -1
  ${If} $R5 != "\"
    StrCpy $R0 "$R0\"
  ${EndIf}

  ; Block Program Files (64/32) and Windows directories
  StrCpy $R1 "$PROGRAMFILES64\"
  Call CheckProtectedPrefix
  ${If} $R2 == 1
    Goto blocked_sys_dir
  ${EndIf}
  StrCpy $R1 "$PROGRAMFILES32\"
  Call CheckProtectedPrefix
  ${If} $R2 == 1
    Goto blocked_sys_dir
  ${EndIf}
  StrCpy $R1 "$WINDIR\"
  Call CheckProtectedPrefix
  ${If} $R2 == 1
    Goto blocked_sys_dir
  ${EndIf}
  Goto check_writable

  blocked_sys_dir:
    MessageBox MB_OK|MB_ICONSTOP "${APP_NAME} stores databases, models, and settings inside its installation folder without using AppData.$\r$\n$\r$\nProgram Files and Windows folders are read-only without administrator rights. Choose a writable folder, such as:$\r$\nC:\RoninAssistant or E:\App\RoninAssistant" /SD IDOK
    Abort

  check_writable:
    StrCpy $R0 "$INSTDIR"
    Call CheckDirWritable
    ${If} $R2 != 1
      MessageBox MB_OK|MB_ICONSTOP "Cannot write to the selected folder:$\r$\n$INSTDIR$\r$\n$\r$\nPlease choose another drive or user directory (for example, D:\RoninAssistant or $DOCUMENTS\RoninAssistant)." /SD IDOK
      Abort
    ${EndIf}

  ; Warn once on fresh install if path contains non-ASCII characters
  ${IfNot} ${FileExists} "$INSTDIR\app\ui\desktop.py"
    !insertmacro CHECK_NONASCII "$INSTDIR"
    ${If} $R9 <> 0
      MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "The selected path contains non-ASCII characters:$\r$\n$INSTDIR$\r$\n$\r$\nSome native ONNX/audio libraries work more reliably in an ASCII-only path (such as C:\RoninAssistant or E:\RoninAssistant).$\r$\n$\r$\nInstall here anyway?" /SD IDYES IDYES +2
      Abort
    ${EndIf}
  ${EndIf}
FunctionEnd

; ---------- Main installation sections ----------
Section "${APP_NAME}" SecMain
  SectionIn RO

  !insertmacro STOP_RUNNING_APP "$INSTDIR" "1"

  ; Replace only runtime and code directories; preserve data/, agents/, workspace/, and .env
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\app"

  SetOutPath "$INSTDIR"
  File "${STAGE}\${APP_EXE}"
  File "${STAGE}\RoninAssistant-CLI.cmd"
  File "${STAGE}\.ronin_root"
  File "${STAGE}\ronin.ico"

  SetOutPath "$INSTDIR\python"
  File /r "${STAGE}\python\*.*"

  SetOutPath "$INSTDIR\app"
  File /r "${STAGE}\app\*.*"

  CreateDirectory "$INSTDIR\data"
  CreateDirectory "$INSTDIR\agents"
  CreateDirectory "$INSTDIR\workspace"

  ; Seed starter .env only if missing (never overwrite existing user credentials)
  ${IfNot} ${FileExists} "$INSTDIR\.env"
    CopyFiles /SILENT "$INSTDIR\app\.env.example" "$INSTDIR\.env"
  ${EndIf}

  SetOutPath "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  ; Start Menu shortcuts (WorkingDir is $INSTDIR)
  CreateShortcut "$SMPROGRAMS\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\ronin.ico" 0 SW_SHOWNORMAL "" "${APP_NAME}"
  CreateDirectory "$SMPROGRAMS\${APP_NAME} Tools"
  CreateShortcut "$SMPROGRAMS\${APP_NAME} Tools\${APP_NAME} CLI.lnk" "$INSTDIR\RoninAssistant-CLI.cmd" "" "$INSTDIR\ronin.ico" 0 SW_SHOWNORMAL "" "${APP_NAME} Terminal CLI"

  ; Add/Remove Programs (HKCU per-user)
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "${APP_PUBLISHER}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${UNINSTALL_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "EstimatedSize" "$0"

  ; Post-install runtime verification
  nsExec::ExecToLog '"$INSTDIR\python\python.exe" -B -X utf8 "$INSTDIR\app\packaging\windows\selfcheck.py" --packaged --quiet'
  Pop $0
  ${If} $0 != "0"
    IfSilent skip_selfcheck_msg
      MessageBox MB_OK|MB_ICONEXCLAMATION "${APP_NAME} runtime verification failed (exit code $0).$\r$\n$\r$\nAn antivirus program may have blocked a file inside:$\r$\n$INSTDIR" /SD IDOK
    skip_selfcheck_msg:
  ${EndIf}

  System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)'
SectionEnd

Section "Desktop shortcut" SecDesk
  SetOutPath "$INSTDIR"
  CreateShortcut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\${APP_EXE}" "" "$INSTDIR\ronin.ico" 0 SW_SHOWNORMAL "" "${APP_NAME}"
SectionEnd

Section /o "Start with Windows" SecAuto
  WriteRegStr HKCU "${RUN_KEY}" "${APP_NAME}" '"$INSTDIR\${APP_EXE}"'
SectionEnd

Section "-Finalize"
  ${IfNot} ${SectionIsSelected} ${SecDesk}
    Delete "$DESKTOP\${APP_NAME}.lnk"
  ${EndIf}
  ${IfNot} ${SectionIsSelected} ${SecAuto}
    DeleteRegValue HKCU "${RUN_KEY}" "${APP_NAME}"
  ${EndIf}
SectionEnd

; ---------- Lifecycle callbacks ----------
Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_OK|MB_ICONSTOP "${APP_NAME} requires 64-bit Windows (x64)." /SD IDOK
    Abort
  ${EndIf}

  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "RoninAssistantSetup") p .r1 ?e'
  Pop $0
  ${If} $0 == 183
    MessageBox MB_OK|MB_ICONINFORMATION "${APP_NAME} Setup is already running." /SD IDOK
    Abort
  ${EndIf}

  ; Preserve previous Desktop shortcut and Autostart selections on upgrades
  ${If} ${FileExists} "$INSTDIR\app\ui\desktop.py"
    ReadRegStr $R2 HKCU "${RUN_KEY}" "${APP_NAME}"
    ${If} $R2 != ""
      !insertmacro SelectSection ${SecAuto}
    ${Else}
      !insertmacro UnselectSection ${SecAuto}
    ${EndIf}
    ${IfNot} ${FileExists} "$DESKTOP\${APP_NAME}.lnk"
      !insertmacro UnselectSection ${SecDesk}
    ${EndIf}
  ${EndIf}
FunctionEnd

Function .onInstSuccess
  IfSilent done
  SetRegView 32
  ReadRegStr $0 HKLM "SOFTWARE\Microsoft\EdgeUpdate\Clients\${WEBVIEW2_GUID}" "pv"
  ${If} $0 == ""
  ${OrIf} $0 == "0.0.0.0"
    ReadRegStr $0 HKCU "SOFTWARE\Microsoft\EdgeUpdate\Clients\${WEBVIEW2_GUID}" "pv"
  ${EndIf}
  SetRegView 64
  ${If} $0 == ""
  ${OrIf} $0 == "0.0.0.0"
    MessageBox MB_YESNO|MB_ICONINFORMATION "Microsoft Edge WebView2 Runtime was not detected on this PC. It is required for the desktop window.$\r$\n$\r$\nOpen the official Microsoft WebView2 download page now?" /SD IDNO IDNO done
    ExecShell "open" "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
  ${EndIf}
  done:
FunctionEnd

; ---------- Uninstaller ----------
Section "Uninstall"
  !insertmacro STOP_RUNNING_APP "$INSTDIR" "0"

  Delete "$SMPROGRAMS\${APP_NAME}.lnk"
  RMDir /r "$SMPROGRAMS\${APP_NAME} Tools"
  Delete "$DESKTOP\${APP_NAME}.lnk"
  DeleteRegValue HKCU "${RUN_KEY}" "${APP_NAME}"
  DeleteRegKey HKCU "${UNINSTALL_KEY}"

  ; Remove only runtime and application files; preserve data/, agents/, workspace/, and .env by default
  RMDir /r "$INSTDIR\python"
  RMDir /r "$INSTDIR\app"
  Delete "$INSTDIR\${APP_EXE}"
  Delete "$INSTDIR\RoninAssistant-CLI.cmd"
  Delete "$INSTDIR\.ronin_root"
  Delete "$INSTDIR\ronin.ico"
  Delete "$INSTDIR\Uninstall.exe"

  IfSilent skip_user_data_prompt
  ${If} ${FileExists} "$INSTDIR\data\*.*"
  ${OrIf} ${FileExists} "$INSTDIR\agents\*.*"
  ${OrIf} ${FileExists} "$INSTDIR\workspace\*.*"
  ${OrIf} ${FileExists} "$INSTDIR\.env"
    MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also remove user data (data, agents, workspace, and .env)?$\r$\n$\r$\nChoose No to keep your chats, memory, models, and settings." /SD IDNO IDNO skip_user_data_prompt
    RMDir /r "$INSTDIR\data"
    RMDir /r "$INSTDIR\agents"
    RMDir /r "$INSTDIR\workspace"
    Delete "$INSTDIR\.env"
  ${EndIf}
  skip_user_data_prompt:

  RMDir "$INSTDIR"
  System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)'
SectionEnd
