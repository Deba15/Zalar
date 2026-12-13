# Zalar

Maximális tömörítésre hangolt archiváló, saját `.zar` formátummal.

## Telepítés

**Telepítővel (ajánlott):** futtasd a `dist\ZalarSetup-1.5.0.exe`-t. Rendszergazda jog nem kell, a program a
`%LOCALAPPDATA%\Programs\Zalar` mappába kerül. A telepítő beállítja:
- Start menü parancsikont (és kérésre asztali ikont),
- a `.zar` társítást és a klasszikus „Zalar ▸” jobb klikkes menüt,
- a Windows 11 felső szintű menüt (egyszeri rendszergazdai jóváhagyással, Fejlesztői mód nélkül, lásd lent).

Eltávolítás: Gépház → Alkalmazások → Zalar archiváló. Az eltávolító a menüket, a társítást és a Windows 11 csomagot is
visszavonja. Frissítéshez elég az új telepítőt futtatni.

**Hordozható változat:** csomagold ki a `dist\Zalar-1.5.0-win64.zip` fájlt bárhová, majd:
- **`Zalar.exe`**: a grafikus program
- **`zalar-cli.exe`**: parancssor, ugyanazokkal a parancsokkal, mint lent (`zalar-cli a archivum.zar mappa`)

Az Intéző integrációhoz indítsd el a `Zalar.exe`-t, és kattints az **Intéző menü** gombra. Ha később áthelyezed a mappát,
kattints rá újra.

Újraépítés a forrásból: `build\build.bat` (ikon, Rust menübővítmény, PyInstaller build, ZIP és telepítő egy lépésben;
kell hozzá Python, Rust `x86_64-pc-windows-gnu` eszközlánccal, Inno Setup 6, és az aláíráshoz a `build\tools\sdk-x64`
(Microsoft.Windows.SDK.BuildTools NuGet: makeappx, signtool) meg a „CN=Zalar” tanúsítvány a felhasználói tárban).

**Megjegyzés:** a Microsoft Store-ból telepített Python virtualizálja a registryt, ezért forrásból futtatva
(`Zalar.pyw`) az Intéző menü nem állítható be. A program ezt jelzi; ilyenkor a `Zalar.exe`-t használd.

## Indítás forrásból

```
pip install -r requirements.txt
```

- **Grafikus felület:** dupla klikk a `Zalar.pyw` fájlra
- **Parancssor:**
  ```
  python -m zalar a archivum.zar fajl mappa ...   # tömörítés (alapból Maximum szint)
  python -m zalar a titkos.zar mappa -e           # jelszóval (bekéri)
  python -m zalar a csomag.zip mappa              # ZIP, amit Zalar nélkül is bárki kibont
  python -m zalar a archivum.zar ujfajl -d docs   # MEGLÉVŐ archívumba: hozzáadás a docs mappába
  python -m zalar x archivum.zar -o celmappa      # kibontás (fájlnevek megadhatók a végén)
  python -m zalar l archivum.zar                  # listázás
  python -m zalar t archivum.zar                  # integritás ellenőrzése
  python -m zalar d archivum.zar data/regi        # törlés (mappa teljes tartalommal); -o: utána optimalizál
  python -m zalar o archivum.zar                  # optimalizálás: a törölt/felülírt adatok helyének visszanyerése
  ```
  Szintek: `-l 1` gyors, `-l 2` normál, `-l 3` maximum.

## ZIP kimenet

Ha az archívumot olyannak küldöd, akinek nincs Zalarja, készíts ZIP-et: a Windows Intézője, a 7-Zip, a WinRAR,
a macOS és a telefonok is kibontják. A felületen az új archívum ablakában a **Formátum** választóban, parancssorban a
`.zip` végű névvel, az Intézőben a **Gyors tömörítés: azonos nevű .zip** menüponttal kérhető. A felület megjegyzi,
melyik formátumot választottad utoljára.

- Csak Deflate tömörítést használ (vagy tárolást, ha a fájl nem tömöríthető), mert azt minden kicsomagoló ismeri.
- A **Maximum** szint Zopflival dolgozik: ez szabványos Deflate, csak alaposabb, így kb. 3–8%-kal kisebb a szokásos
  ZIP-nél, de sokkal lassabb. 32 MB fölötti fájlokra a sima Deflate legerősebb beállítását használja,
  64 MB fölött pedig darabonként tömörít, hogy ne kelljen az egész fájlt a memóriába tölteni.
- A .zar-nál jellemzően nagyobb lesz, mert a ZIP nem ismeri a Zalar algoritmusait és a duplikáció-szűrést.
- Jelszó nincs: a régi ZIP-titkosítás gyenge, az AES-es ZIP-et pedig a Windows nem tudja megnyitni.
  Titkosításhoz .zar kell.
- Meglévő ZIP-hez nem lehet hozzáadni; a Zalar ZIP-et nem nyit meg és nem bont ki (arra ott a Windows).
- UTF-8 fájlnevek (ékezetek), üres mappák, módosítási dátumok, 4 GB fölötti fájlok (ZIP64) is működnek.

## Hozzáadás meglévő archívumhoz

Ha az `a` parancs célarchívuma már létezik, a fájlok **hozzáadódnak**, a régi tartalom nem tömörítődik újra
(a `-n` kapcsolóval inkább felülírja az archívumot egy újjal).

- `-d MAPPA`: célmappa az archívumon belül; ha még nem létezik, létrejön
- `-u replace|skip|newer`: azonos nevű elemnél felülír (alapértelmezett), kihagy, vagy csak akkor ír felül, ha az új fájl frissebb (biztonsági mentés frissítéséhez)
- Titkosított archívumhoz ugyanaz a jelszó kell, az új blokkok is titkosítva lesznek
- A duplikáció-szűrés a már bent lévő tartalommal is működik: ha az új fájl tartalma már szerepel, nem tárolja újra
- Hiba, rossz jelszó vagy megszakítás esetén az archívum bájtra változatlan marad

A felületen: nyisd meg az archívumot, és húzd rá a fájlokat, vagy kattints a **Hozzáadás** / **Mappa** gombra.
A célmappa a fában kijelölt mappa.

**Tudnivaló:** felülíráskor a régi verzió adata a helyén marad az archívumban, csak a tartalomjegyzékből kerül ki.
A helyét az **optimalizálás** nyeri vissza (lásd lent).

## Törlés és optimalizálás

**Törlés** (`d` parancs, a felületen a **Törlés** gomb vagy a Delete billentyű): azonnali, mert csak a tartalomjegyzékből
veszi ki az elemeket. A törölt adat helye az optimalizálásig foglalt marad; ennek becsült méretét a listázás,
az Infó ablak és az állapotsor is mutatja.

**Optimalizálás** (`o` parancs, **Optimalizálás** gomb):
- a teljesen ép blokkokat bájtra változatlanul átmásolja (nincs újratömörítés, titkosítva is működik)
- a teljesen törölt blokkokat elhagyja
- csak a részben törölt blokkok megmaradt tartalmát tömöríti újra
- új fájlba dolgozik, és csak a végén cseréli le az eredetit, így hiba vagy megszakítás esetén az eredeti
  bájtra változatlan marad
- a duplikáció-szűrés miatt közös tartalom addig megmarad, amíg legalább egy fájl hivatkozik rá

Az optimalizáláshoz ideiglenesen nagyjából az archívum méretének megfelelő szabad hely kell ugyanazon a meghajtón.

## Miért tömörít jobban

1. **Fájltípus-felismerés**: szöveg, futtatható kód, hang/kép nyers adat, egyéb bináris, és a már tömörített fájlok (jpg, mp4, zip…) csoportja.
2. **Csoportonként más motor**: PPMd (szöveg), LZMA2 + x86 BCJ szűrő (exe/dll), LZMA2 + delta szűrő (wav/bmp), Zstandard, Brotli.
3. **Maximum szinten a jelöltek versenyeznek**: a nagy blokkoknál egy mintán választ, és a két legjobbal teljes tömörítést végez, a kisebb méret nyer.
4. **Tömör (solid) blokkok, legfeljebb 256 MB-os szótárral**, az azonos kiterjesztésű fájlok egymás mellett.
5. **Duplikáció-szűrés**: az azonos tartalmú fájlokat csak egyszer tárolja.
6. **A tömöríthetetlen adatot felismeri**, és csak eltárolja, így nem pazarol időt.

## Mérések (WinRAR 5, `-m5 -md1g -s` = a legerősebb beállítás)

| Adat | Eredeti | WinRAR | Zalar | Különbség |
|---|---|---|---|---|
| Python forráskód | 4.4 MB | 945 KB | 817 KB | **−14%** |
| Vegyes (kód + exe/dll + duplikátum) | 11.7 MB | 3.85 MB | 3.58 MB | **−7%** |
| Qt DLL-ek + fordítások | 90.8 MB | 19.6 MB | 18.2 MB | **−7%** |

**Hátrány:** a Maximum szint lényegesen lassabb a WinRAR-nál (90 MB nagyjából 40 mp alatt, a WinRAR néhány másodperc alatt).

## Funkciók

- AES-256-GCM titkosítás scrypt kulcsképzéssel; a fájlnevek is titkosítva vannak, és minden blokk hitelesített (a manipuláció kiderül)
- BLAKE2b ellenőrzőösszeg minden fájlra, kibontáskor automatikus ellenőrzés
- Archívum böngészése, egy fájl megnyitása dupla klikkel a teljes kibontás nélkül
- Kijelölt elemek kibontása
- Fogd és vidd, sötét téma, folyamatjelző becsült hátralévő idővel, megszakítás
- Intéző integráció („Intéző menü” gomb): WinRAR-szerű „Zalar ▸” almenü, `.zar` társítás (csak HKCU), lásd lent
- Védelem a rosszindulatú útvonalak ellen (`../` a célmappán kívülre írás ellen)
- Üres mappák, módosítási dátumok és ékezetes nevek megőrzése

## Jobb klikkes menü (Intéző)

A `Zalar.exe` **Intéző menü** gombjával kapcsolható be, illetve távolítható el. A WinRAR-hoz hasonló **„Zalar ▸”** almenüt ad:

| Hol | Menüpont | Mit csinál |
|---|---|---|
| fájlok, mappák | Hozzáadás az archívumhoz... | új archívum párbeszédablak (formátum, név, szint, jelszó) |
| fájlok, mappák | Gyors tömörítés: azonos nevű .zar | `név.zar` a fájl mellé (több elemnél a mappa nevével), párbeszéd nélkül; ha már létezik, hozzáad |
| fájlok, mappák | Gyors tömörítés: azonos nevű .zip | ugyanígy, csak ZIP-be (Maximum szinten); ha már létezik, rákérdez a felülírásra |
| .zar fájl | Megnyitás a Zalarral | böngészés |
| .zar fájl | Kibontás ide | a tartalom az archívum mappájába |
| .zar fájl | Kibontás azonos nevű mappába | `név\` mappába; ha az archívumban egyetlen azonos nevű gyökérmappa van, nem ágyazza be duplán |
| .zar fájl | Kibontás... | célmappa választása |
| .zar fájl | Archívum ellenőrzése | ellenőrzőösszeg-vizsgálat |

A Windows 11 felső szintű menüjében (lásd lent) a „.zip” gyors menüpont még nincs meg; ott a
„Hozzáadás az archívumhoz...” ablakban választható a ZIP.

- Több kijelölt elemnél egyetlen művelet készül (az Intéző elemenként indítja a programot, a Zalar ezeket összegyűjti).
- Ha kibontáskor már léteznek a fájlok, rákérdez: felülírás, meglévők kihagyása vagy mégse.
- Titkosított archívumnál jelszót kér, és hibás jelszó után újra megkérdezi.

### Windows 11 felső szintű menü

A klasszikus menü Windows 11-en a „További lehetőségek megjelenítése” alatt van. A WinRAR-hoz hasonló
**felső szintű** megjelenéshez a Zalar egy saját menübővítményt (`ZalarShell.dll`, Rust, IExplorerCommand) és egy
ritka (sparse) csomagot használ, dinamikus feliratokkal (pl. `Hozzáadás ehhez: "név.zar"`, `Kibontás ide: "név\"`).

A csomag (`msix\Zalar.msix`) egy saját, **„CN=Zalar”** tanúsítvánnyal van aláírva. A Windows akkor fogadja el
Fejlesztői mód nélkül, ha a tanúsítvány megbízható a gépen: ezt a telepítő (vagy a `Zalar.exe` → **Intéző menü** →
**Windows 11 menü be**) egyetlen rendszergazdai jóváhagyással elintézi (a gép *TrustedPeople* tárába kerül).
Az eltávolító ki is veszi onnan. Ha nincs aláírt csomag, a Fejlesztői módos regisztráció a tartalék.

Mivel a tanúsítvány saját, a telepítő maga (`ZalarSetup.exe`) nincs megbízhatóan aláírva: a SmartScreen ismeretlen
kiadóként figyelmeztethet („További információ” → „Futtatás mindenképp”).

**Aláíró kulcs:** a titkos kulcs a fejlesztő gépén van (`Cert:\CurrentUser\My`, „Zalar csomagaláíró”), sosem kerül a
csomagba; csak a nyilvános rész (`build\installer\Zalar.cer`). Ha elveszik (pl. Windows-újratelepítés), új tanúsítvány
kell, és a felhasználóknak újra kell telepíteniük. Mentés: `certmgr.msc` → Személyes → Tanúsítványok → exportálás
titkos kulccsal (.pfx, erős jelszóval), biztonságos helyre.

Bekapcsolás utólag: `Zalar.exe` → **Intéző menü** → **Windows 11 menü be / frissítés**; ha még nem látszik, nyisd meg
újra az Intéző ablakot.

A csomag a Zalar mappájára hivatkozik: ha áthelyezed a mappát, kattints újra a gombra.

**Biztonság:** a DLL az Intéző folyamatában fut, ezért minden belépési pontja hibavédett (egy hiba legfeljebb
eltünteti a menüpontot, az Intézőt nem állítja le). A menüpontok csak a `Zalar.exe`-t indítják a kijelölt elemekkel.
Nagyon sok kijelölt elemnél (a parancssor hosszkorlátja fölött) listafájlon keresztül adja át őket.

Fejlesztői teszt Intéző nélkül: `shellext\examples\probe.rs` (`cargo run --release --example probe -- <dll> <fájlok>`).

## Fájlformátum

Lásd a leírást a `zalar/archive.py` elején. A kodek- és szűrőazonosítók (`zalar/codecs.py`) a formátum részei, ezért nem szabad megváltoztatni őket.

## Tervben

- Helyreállítási adat (Reed–Solomon) a sérült archívumok javításához
- Darabolt (többkötetes) archívum
