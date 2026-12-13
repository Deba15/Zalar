; Zalar archiváló - Inno Setup telepítő
; Fordítás: build\build.bat (vagy: ISCC /DMyAppVersion=1.4.0 build\installer\zalar.iss)
; Felhasználónként telepít (%LOCALAPPDATA%\Programs\Zalar), rendszergazda jog nem kell.

#ifndef MyAppVersion
  #define MyAppVersion "1.6.0"
#endif
#ifndef CertThumb
  #define CertThumb ""
#endif
#define MyAppName "Zalar"
#define Dist "..\..\dist\Zalar"

[Setup]
AppId={{2E9F7585-8B1F-4EA5-A3BC-1756D7EF62AD}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=Zalar
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=ZalarSetup-{#MyAppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\..\zalar\assets\zalar.ico
WizardImageFile=wiz_large.bmp
WizardSmallImageFile=wiz_small.bmp
UninstallDisplayIcon={app}\Zalar.exe
UninstallDisplayName=Zalar archiváló
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
ChangesAssociations=yes
; Csak a saját programjainkat zárja be frissítéskor (a DLL miatt különben az Intézőt is felajánlaná)
CloseApplications=yes
CloseApplicationsFilter=Zalar.exe,zalar-cli.exe
RestartApplications=no
VersionInfoVersion={#MyAppVersion}
VersionInfoDescription=Zalar archiváló telepítő

[Languages]
Name: "hu"; MessagesFile: "compiler:Languages\Hungarian.isl"

[Messages]
hu.WelcomeLabel2=Ez a varázsló telepíti a(z) [name/ver] archiválót a számítógépre.%n%nA Zalar a saját .zar formátumával a WinRAR-nál kisebb archívumokat készít, AES-256 titkosítással, és beépül az Intéző jobb klikkes menüjébe.%n%nCsak a saját felhasználódnak települ. Rendszergazdai jóváhagyást csak a Windows 11 menü kér (egyszer).

[Tasks]
Name: "contextmenu"; Description: "„Zalar ▸” almenü a jobb klikkes menüben (klasszikus menü)"; GroupDescription: "Intéző integráció:"
Name: "win11menu"; Description: "Windows 11 felső szintű menü (egyszeri rendszergazdai jóváhagyást kér)"; GroupDescription: "Intéző integráció:"; Check: IsWin11
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; Régi menübővítmény-verziók (a DLL neve verziót tartalmaz; ha az Intéző épp fogja, marad, és nem akadályoz)
Type: files; Name: "{app}\ZalarShell-*.dll"

[Files]
Source: "{#Dist}\*"; DestDir: "{app}"; Excludes: "ZalarShell-*.dll"; Flags: ignoreversion recursesubdirs createallsubdirs
; Azonos verziójú, épp betöltött DLL-t nem kell felülírni (a tartalma ugyanaz)
Source: "{#Dist}\ZalarShell-*.dll"; DestDir: "{app}"; Flags: onlyifdoesntexist

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\Zalar.exe"; Comment: "Zalar archiváló"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\Zalar.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Zalar.exe"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Jobb klikkes menü, .zar társítás és a Windows 11 csomag eltávolítása még a fájlok törlése előtt
Filename: "{app}\Zalar.exe"; Parameters: "--unregister-shell"; Flags: runhidden waituntilterminated; RunOnceId: "ZalarUnregisterShell"

[UninstallDelete]
Type: files; Name: "{app}\ZalarShell-*.dll"
; a Windows a regisztrált csomag mappájában metaadatot hoz létre (microsoft.system.package.metadata)
Type: filesandordirs; Name: "{app}\msix"
Type: dirifempty; Name: "{app}"

[Code]
const
  CertThumb = '{#CertThumb}';
  CertKey = 'SOFTWARE\Microsoft\SystemCertificates\TrustedPeople\Certificates\';

function IsWin11: Boolean;
begin
  // 10.0.22000 = Windows 11
  Result := GetWindowsVersion >= $0A0055F0;
end;

// A Zalar saját („CN=Zalar”) tanúsítványa megbízható-e a gépen (a Windows 11 menücsomag aláírása miatt kell)
function CertTrusted: Boolean;
begin
  Result := (CertThumb <> '') and RegKeyExists(HKLM64, CertKey + CertThumb);
end;

// Rendszergazdaként futtat egy certutil parancsot (UAC-kérdés). Igaz, ha elindult (a ShellExec a kilépési
// kódot nem adja vissza, ezért a sikert a hívó a tanúsítványtárból ellenőrzi).
function RunCertutilElevated(Params: String): Boolean;
var
  Err: Integer;
begin
  Result := ShellExec('runas', 'certutil.exe', Params, '', SW_HIDE, ewWaitUntilTerminated, Err);
end;

// Telepítés után: Intéző-integráció a kiválasztott feladatok szerint (a Zalar.exe végzi, ablak nélkül)
procedure CurStepChanged(CurStep: TSetupStep);
var
  Args: String;
  Rc: Integer;
begin
  if CurStep <> ssPostInstall then
    Exit;
  WizardForm.StatusLabel.Caption := 'Intéző integráció beállítása...';
  if WizardIsTaskSelected('win11menu') and not CertTrusted then
    if not (RunCertutilElevated('-addstore TrustedPeople "' + ExpandConstant('{app}\msix\Zalar.cer') + '"') and CertTrusted) then
      MsgBox('A Windows 11 menü most kimarad, mert a rendszergazdai jóváhagyás elmaradt.' + #13#10 +
        'Később a Zalarban: Intéző menü → Windows 11 menü be.', mbInformation, MB_OK);
  Args := '--register-shell assoc';
  if WizardIsTaskSelected('contextmenu') then
    Args := Args + ' classic';
  if WizardIsTaskSelected('win11menu') then
    Args := Args + ' modern';
  if not Exec(ExpandConstant('{app}\Zalar.exe'), Args, '', SW_HIDE, ewWaitUntilTerminated, Rc) then
    Rc := 1;
  if Rc = 1 then
    MsgBox('Az Intéző integrációt nem sikerült beállítani.' + #13#10 +
      'Később a Zalarban az Intéző menü gombbal megpróbálhatod újra.', mbError, MB_OK);
end;

// Eltávolításkor a tanúsítványt is kivesszük a megbízhatók közül (UAC-kérdés; ha elutasítják, marad)
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and CertTrusted then
    RunCertutilElevated('-delstore TrustedPeople ' + CertThumb);
end;
