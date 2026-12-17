[Setup]
AppId=TaxCalcEngineDesktop
AppName=Tax Calc Engine
AppVersion=0.4.0
DefaultDirName={localappdata}\Programs\TaxCalcEngine
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
OutputDir=release
OutputBaseFilename=TaxCalcEngine-Setup-0.4.0
UninstallDisplayIcon={app}\TaxCalcEngine.exe
Compression=lzma/fast
WizardStyle=modern
[Files]
Source: "dist\TaxCalcEngine.exe"; DestDir: "{app}"; Flags: ignoreversion
[Icons]
Name: "{userprograms}\Tax Calc Engine"; Filename: "{app}\TaxCalcEngine.exe"
Name: "{userdesktop}\Tax Calc Engine"; Filename: "{app}\TaxCalcEngine.exe"
[Run]
Filename: "{app}\TaxCalcEngine.exe"; Description: "Open Tax Calc Engine"; Flags: nowait postinstall skipifsilent
