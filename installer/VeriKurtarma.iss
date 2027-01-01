; Veri Kurtarma - Inno Setup betigi
; Derleme: ISCC.exe installer\VeriKurtarma.iss  (proje klasorunden)

#define MyAppName "Veri Kurtarma"
#define MyAppVersion "1.0.0"
#define MyAppExe "VeriKurtarma.exe"

[Setup]
AppId={{8F3C2A6E-5B1D-4C7A-9E2F-1A2B3C4D5E6F}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=Yerel Kurulum
DefaultDirName={autopf}\VeriKurtarma
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\installer_cikti
OutputBaseFilename=VeriKurtarma-Kurulum-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExe}

[Languages]
Name: "turkish"; MessagesFile: "compiler:Languages\Turkish.isl"

[Tasks]
Name: "desktopicon"; Description: "Masaustu simgesi olustur"; GroupDescription: "Ek simgeler:"

[Files]
Source: "..\dist\VeriKurtarma.exe"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{group}\{#MyAppName} kaldir"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "{#MyAppName} uygulamasini baslat"; Flags: nowait postinstall skipifsilent shellexec
