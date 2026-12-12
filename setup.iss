#ifndef AppVersion
  #define AppVersion "1.1.5.14"
#endif

[Setup]
AppId=VRCRewind.lolitskoda
AppName=VRC Rewind
AppVersion={#AppVersion}
AppPublisher=lolitskoda
AppPublisherURL=https://github.com/lolitskoda/vrc-rewind
DefaultDirName={autopf}\VRC Rewind
DefaultGroupName=VRC Rewind
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
UsePreviousPrivileges=no
ArchitecturesAllowed=x64compatible
DisableProgramGroupPage=yes
OutputDir=dist
OutputBaseFilename=VRCRewind-Setup
SetupIconFile=rewind.ico
UninstallDisplayIcon={app}\VRCRewind.exe
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Files]
Source: "dist\VRCRewind.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\VRC Rewind"; Filename: "{app}\VRCRewind.exe"

[Run]
Filename: "{app}\VRCRewind.exe"; Description: "Open VRC Rewind"; Flags: postinstall nowait skipifsilent runasoriginaluser

[Code]
const
  StartupKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  StartupName = 'VRCRewind';

function InstalledStartupCommand: String;
begin
  Result := '"' + ExpandConstant('{app}\VRCRewind.exe') + '" --background';
end;

function IsOurStartup: Boolean;
var
  Command: String;
begin
  Result := RegQueryStringValue(HKCU, StartupKey, StartupName, Command)
    and (CompareText(Command, InstalledStartupCommand) = 0);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and (not IsAdminInstallMode) and RegValueExists(HKCU, StartupKey, StartupName) then
    RegWriteStringValue(HKCU, StartupKey, StartupName, InstalledStartupCommand);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usUninstall) and (not IsAdminInstallMode) and IsOurStartup then
    RegDeleteValue(HKCU, StartupKey, StartupName);
end;
