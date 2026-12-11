#ifndef AppVersion
  #define AppVersion "0.3.0"
#endif

[Setup]
AppId=VRCRewind.lolitskoda
AppName=VRC Rewind
AppVersion={#AppVersion}
AppPublisher=lolitskoda
AppPublisherURL=https://github.com/lolitskoda/vrc-rewind
DefaultDirName={localappdata}\Programs\VRC Rewind
DefaultGroupName=VRC Rewind
PrivilegesRequired=lowest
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
Name: "{userprograms}\VRC Rewind"; Filename: "{app}\VRCRewind.exe"

[Run]
Filename: "{app}\VRCRewind.exe"; Description: "Open VRC Rewind"; Flags: postinstall nowait skipifsilent

[Code]
function IsOurStartup: Boolean;
var
  Command: String;
begin
  Result := RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'VRCRewind', Command)
    and (CompareText(Command, '"' + ExpandConstant('{app}\VRCRewind.exe') + '" --background') = 0);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usUninstall) and IsOurStartup then
    RegDeleteValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Run', 'VRCRewind');
end;
