#![allow(non_snake_case)]
//! Zalar – Windows 11 Intéző menübővítmény.
//!
//! Felső szintű „Zalar ▸” menü a Windows 11 rövidített jobb klikkes menüjében (IExplorerCommand).
//! A menüpontok a mellette lévő Zalar.exe-t indítják a kijelölt elemekkel; a tényleges munka ott történik.
//! Fontos: ez a DLL az explorer.exe folyamatában fut, ezért minden belépési pont pánik-védett,
//! és sehol nincs unwrap – egy hiba legfeljebb azt okozza, hogy a menüpont nem jelenik meg.

use std::ffi::c_void;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicIsize, AtomicUsize, Ordering};

use windows::Win32::Foundation::*;
use windows::Win32::System::Com::*;
use windows::Win32::System::LibraryLoader::GetModuleFileNameW;
use windows::Win32::System::SystemServices::DLL_PROCESS_ATTACH;
use windows::Win32::UI::Shell::*;
use windows::core::*;

/// A COM osztály azonosítója – ugyanez szerepel a csomagleíróban (AppxManifest.xml).
pub const CLSID_ZALAR: GUID = GUID::from_u128(0xed1621a8_c703_489e_943c_cf72896dea33);

static DLL_MODULE: AtomicIsize = AtomicIsize::new(0);

const ECS_ENABLED: u32 = 0;
const ECS_HIDDEN: u32 = 2;
const ECF_DEFAULT: u32 = 0;
const ECF_HASSUBCOMMANDS: u32 = 1;
/// Ennél hosszabb parancssor helyett listafájlt adunk át (a Windows korlátja 32767 karakter).
const MAX_CMDLINE: usize = 30000;

fn guard<T>(f: impl FnOnce() -> Result<T>) -> Result<T> {
    catch_unwind(AssertUnwindSafe(f)).unwrap_or_else(|_| Err(E_FAIL.into()))
}

// ---------------------------------------------------------------- segédek

fn module_dir() -> Option<PathBuf> {
    let mut buf = [0u16; 32768];
    let module = HMODULE(DLL_MODULE.load(Ordering::Relaxed) as *mut c_void);
    let n = unsafe { GetModuleFileNameW(module, &mut buf) } as usize;
    if n == 0 {
        return None;
    }
    PathBuf::from(String::from_utf16_lossy(&buf[..n])).parent().map(Path::to_path_buf)
}

fn zalar_exe() -> Option<PathBuf> {
    let exe = module_dir()?.join("Zalar.exe");
    exe.exists().then_some(exe)
}

/// A kijelölt elemek fájlrendszerbeli útvonalai (None, ha valamelyik nem fájl/mappa, pl. „Ez a gép”).
fn selection(items: Option<&IShellItemArray>) -> Option<Vec<PathBuf>> {
    let arr = items?;
    unsafe {
        let count = arr.GetCount().ok()?;
        let mut out = Vec::with_capacity(count as usize);
        for i in 0..count {
            let item = arr.GetItemAt(i).ok()?;
            let name = item.GetDisplayName(SIGDN_FILESYSPATH).ok()?;
            let s = name.to_string().unwrap_or_default();
            CoTaskMemFree(Some(name.0 as *const c_void));
            if s.is_empty() {
                return None;
            }
            out.push(PathBuf::from(s));
        }
        (!out.is_empty()).then_some(out)
    }
}

/// .zar vagy .zip fájl: ezeken a kibontó menüpontok jelennek meg.
fn is_archive(p: &Path) -> bool {
    p.extension().is_some_and(|e| e.eq_ignore_ascii_case("zar") || e.eq_ignore_ascii_case("zip")) && p.is_file()
}

fn stem(p: &Path) -> String {
    p.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default()
}

/// A gyors tömörítés célarchívumának neve – ugyanaz a szabály, mint a Zalar.exe quick_target()-jében.
fn quick_name(paths: &[PathBuf], ext: &str) -> String {
    if paths.len() == 1 {
        let p = &paths[0];
        let base = if p.is_dir() {
            p.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default()
        } else {
            stem(p)
        };
        return format!("{base}.{ext}");
    }
    let parent = paths[0].parent().and_then(Path::file_name);
    format!("{}.{ext}", parent.map(|s| s.to_string_lossy().into_owned()).unwrap_or_else(|| "archivum".into()))
}

fn to_pwstr(s: &str) -> Result<PWSTR> {
    let wide: Vec<u16> = s.encode_utf16().chain(std::iter::once(0)).collect();
    unsafe { SHStrDupW(PCWSTR(wide.as_ptr())) }
}

fn launch(flag: &str, paths: &[PathBuf]) -> Result<()> {
    let exe = zalar_exe().ok_or(Error::from(ERROR_FILE_NOT_FOUND.to_hresult()))?;
    let mut args: Vec<String> = vec![flag.to_string()];
    let total: usize = paths.iter().map(|p| p.as_os_str().len() + 3).sum();
    if total > MAX_CMDLINE {
        // Nagyon sok kijelölt elem: listafájlon keresztül adjuk át (a Zalar.exe olvassa és törli)
        let list = std::env::temp_dir().join(format!("zalar_lista_{}_{}.txt", std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0)));
        let body: String = paths.iter().map(|p| format!("{}\n", p.display())).collect();
        std::fs::write(&list, body).map_err(|_| Error::from(E_FAIL))?;
        args.push("--from-list".into());
        args.push(list.display().to_string());
    } else {
        args.extend(paths.iter().map(|p| p.display().to_string()));
    }
    // Tesztelési mód: a parancssort fájlba írjuk indítás helyett (lásd examples/probe.rs)
    if let Ok(dry) = std::env::var("ZALAR_SHELL_DRYRUN") {
        let line = format!("{} {}\n", exe.display(), args.join(" | "));
        return std::fs::write(dry, line).map_err(|_| Error::from(E_FAIL));
    }
    std::process::Command::new(exe).args(args).spawn().map(|_| ()).map_err(|_| Error::from(E_FAIL))
}

// ---------------------------------------------------------------- menüpontok

#[derive(Clone, Copy, PartialEq)]
enum Kind {
    Root,
    Add,
    Quick,
    QuickZip,
    Open,
    ExtractHere,
    ExtractTo,
    Extract,
    Test,
}

const SUBCOMMANDS: [Kind; 8] = [Kind::Add, Kind::Quick, Kind::QuickZip, Kind::Open, Kind::ExtractHere, Kind::ExtractTo, Kind::Extract, Kind::Test];

#[implement(IExplorerCommand)]
struct Command {
    kind: Kind,
}

impl Command {
    fn title(&self, paths: Option<&[PathBuf]>) -> String {
        let single = paths.filter(|p| p.len() == 1).map(|p| &p[0]);
        match self.kind {
            Kind::Root => "Zalar".into(),
            Kind::Add => "Hozzáadás az archívumhoz...".into(),
            Kind::Quick => match paths {
                Some(p) => format!("Hozzáadás ehhez: \"{}\"", quick_name(p, "zar")),
                None => "Hozzáadás azonos nevű archívumhoz".into(),
            },
            Kind::QuickZip => match paths {
                Some(p) => format!("Hozzáadás ehhez: \"{}\"", quick_name(p, "zip")),
                None => "Hozzáadás azonos nevű ZIP-hez".into(),
            },
            Kind::Open => "Megnyitás a Zalarral".into(),
            Kind::ExtractHere => "Kibontás ide".into(),
            Kind::ExtractTo => match single {
                Some(p) => format!("Kibontás ide: \"{}\\\"", stem(p)),
                None => "Kibontás külön mappákba".into(),
            },
            Kind::Extract => "Kibontás...".into(),
            Kind::Test => "Archívum ellenőrzése".into(),
        }
    }

    fn visible(&self, paths: &[PathBuf]) -> bool {
        let all_zar = paths.iter().all(|p| is_archive(p));
        match self.kind {
            Kind::Root => true,
            Kind::Add | Kind::Quick | Kind::QuickZip => !all_zar,
            Kind::Open => all_zar && paths.len() == 1,
            Kind::ExtractHere | Kind::ExtractTo | Kind::Extract | Kind::Test => all_zar,
        }
    }

    fn flag(&self) -> &'static str {
        match self.kind {
            Kind::Root => "",
            Kind::Add => "--add",
            Kind::Quick => "--add-quick",
            Kind::QuickZip => "--add-quick-zip",
            Kind::Open => "--open",
            Kind::ExtractHere => "--extract-here",
            Kind::ExtractTo => "--extract-to",
            Kind::Extract => "--extract",
            Kind::Test => "--test",
        }
    }
}

impl IExplorerCommand_Impl for Command_Impl {
    fn GetTitle(&self, items: Option<&IShellItemArray>) -> Result<PWSTR> {
        guard(|| to_pwstr(&self.title(selection(items).as_deref())))
    }

    fn GetIcon(&self, _items: Option<&IShellItemArray>) -> Result<PWSTR> {
        guard(|| {
            if self.kind != Kind::Root {
                return Err(E_NOTIMPL.into());
            }
            let exe = zalar_exe().ok_or(Error::from(E_FAIL))?;
            to_pwstr(&format!("{},0", exe.display()))
        })
    }

    fn GetToolTip(&self, _items: Option<&IShellItemArray>) -> Result<PWSTR> {
        Err(E_NOTIMPL.into())
    }

    fn GetCanonicalName(&self) -> Result<GUID> {
        Ok(GUID::zeroed())
    }

    fn GetState(&self, items: Option<&IShellItemArray>, _ok_to_be_slow: BOOL) -> Result<u32> {
        guard(|| {
            if zalar_exe().is_none() {
                return Ok(ECS_HIDDEN);
            }
            Ok(match selection(items) {
                Some(p) if self.visible(&p) => ECS_ENABLED,
                _ => ECS_HIDDEN,
            })
        })
    }

    fn Invoke(&self, items: Option<&IShellItemArray>, _bind: Option<&IBindCtx>) -> Result<()> {
        guard(|| {
            let paths = selection(items).ok_or(Error::from(E_INVALIDARG))?;
            launch(self.flag(), &paths)
        })
    }

    fn GetFlags(&self) -> Result<u32> {
        Ok(if self.kind == Kind::Root { ECF_HASSUBCOMMANDS } else { ECF_DEFAULT })
    }

    fn EnumSubCommands(&self) -> Result<IEnumExplorerCommand> {
        guard(|| {
            if self.kind != Kind::Root {
                return Err(E_NOTIMPL.into());
            }
            let cmds: Vec<IExplorerCommand> = SUBCOMMANDS.iter().map(|&k| Command { kind: k }.into()).collect();
            Ok(SubCommands { cmds, pos: AtomicUsize::new(0) }.into())
        })
    }
}

#[implement(IEnumExplorerCommand)]
struct SubCommands {
    cmds: Vec<IExplorerCommand>,
    pos: AtomicUsize,
}

impl IEnumExplorerCommand_Impl for SubCommands_Impl {
    fn Next(&self, celt: u32, out: *mut Option<IExplorerCommand>, fetched: *mut u32) -> HRESULT {
        let r = catch_unwind(AssertUnwindSafe(|| {
            let mut n = 0u32;
            while n < celt {
                let i = self.pos.fetch_add(1, Ordering::Relaxed);
                let Some(cmd) = self.cmds.get(i) else { break };
                unsafe { out.add(n as usize).write(Some(cmd.clone())) };
                n += 1;
            }
            if !fetched.is_null() {
                unsafe { fetched.write(n) };
            }
            if n == celt { S_OK } else { S_FALSE }
        }));
        r.unwrap_or(E_FAIL)
    }

    fn Skip(&self, celt: u32) -> Result<()> {
        self.pos.fetch_add(celt as usize, Ordering::Relaxed);
        Ok(())
    }

    fn Reset(&self) -> Result<()> {
        self.pos.store(0, Ordering::Relaxed);
        Ok(())
    }

    fn Clone(&self) -> Result<IEnumExplorerCommand> {
        Ok(SubCommands { cmds: self.cmds.clone(), pos: AtomicUsize::new(self.pos.load(Ordering::Relaxed)) }.into())
    }
}

// ---------------------------------------------------------------- COM gyár és DLL-exportok

#[implement(IClassFactory)]
struct Factory;

impl IClassFactory_Impl for Factory_Impl {
    fn CreateInstance(&self, outer: Option<&IUnknown>, riid: *const GUID, ppv: *mut *mut c_void) -> Result<()> {
        guard(|| {
            if ppv.is_null() || riid.is_null() {
                return Err(E_POINTER.into());
            }
            unsafe { ppv.write(std::ptr::null_mut()) };
            if outer.is_some() {
                return Err(CLASS_E_NOAGGREGATION.into());
            }
            let cmd: IExplorerCommand = Command { kind: Kind::Root }.into();
            unsafe { cmd.query(riid, ppv).ok() }
        })
    }

    fn LockServer(&self, _lock: BOOL) -> Result<()> {
        Ok(())
    }
}

#[unsafe(no_mangle)]
extern "system" fn DllMain(module: HINSTANCE, reason: u32, _reserved: *mut c_void) -> BOOL {
    if reason == DLL_PROCESS_ATTACH {
        DLL_MODULE.store(module.0 as isize, Ordering::Relaxed);
    }
    TRUE
}

#[unsafe(no_mangle)]
extern "system" fn DllGetClassObject(clsid: *const GUID, riid: *const GUID, ppv: *mut *mut c_void) -> HRESULT {
    catch_unwind(AssertUnwindSafe(|| {
        if clsid.is_null() || riid.is_null() || ppv.is_null() {
            return E_POINTER;
        }
        unsafe { ppv.write(std::ptr::null_mut()) };
        if unsafe { *clsid } != CLSID_ZALAR {
            return CLASS_E_CLASSNOTAVAILABLE;
        }
        let factory: IClassFactory = Factory.into();
        unsafe { factory.query(riid, ppv) }
    }))
    .unwrap_or(E_FAIL)
}

#[unsafe(no_mangle)]
extern "system" fn DllCanUnloadNow() -> HRESULT {
    // Az Intéző a DLL-t a menü minden megnyitásakor használja: maradjon betöltve (biztonságosabb).
    S_FALSE
}
