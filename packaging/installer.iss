; Inno Setup script: builds dist\installer\Unearth-Setup-0.1.0.exe
; Build:  "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" packaging\installer.iss
#define AppName "Unearth"
#define AppVersion "0.1.0"
#define AppOwner "Roger"
#define AppContact "0788768148"

[Setup]
AppId={{913FD6CA-E0B1-4F47-8CE9-34C2EA20A9F1}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppOwner}
AppSupportPhone={#AppContact}
AppCopyright=(c) 2026 {#AppOwner}. All rights reserved.
VersionInfoVersion={#AppVersion}
VersionInfoCompany={#AppOwner}
VersionInfoDescription={#AppName} Setup
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
; installs for the current user without admin; the user can choose "all users" instead
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist\installer
OutputBaseFilename=Unearth-Setup-{#AppVersion}
SetupIconFile=..\assets\unearth.ico
UninstallDisplayIcon={app}\Unearth.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\Unearth\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\Unearth.exe"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Unearth.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Unearth.exe"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
