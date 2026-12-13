//! A ZalarShell.dll tesztelése az Intéző nélkül: úgy kérdezi le a menüt, ahogy az explorer.exe tenné.
//!   cargo run --example probe -- <ZalarShell.dll útvonal> <fájl1> [fájl2 ...]
//! A ZALAR_SHELL_DRYRUN környezeti változóval az Invoke csak kiírja a parancssort.

use std::ffi::c_void;

use windows::Win32::System::Com::*;
use windows::Win32::System::LibraryLoader::{GetProcAddress, LoadLibraryW};
use windows::Win32::UI::Shell::Common::ITEMIDLIST;
use windows::Win32::UI::Shell::*;
use windows::core::*;

const CLSID_ZALAR: GUID = GUID::from_u128(0xed1621a8_c703_489e_943c_cf72896dea33);
type GetClassObject = unsafe extern "system" fn(*const GUID, *const GUID, *mut *mut c_void) -> HRESULT;

fn text(p: Result<PWSTR>) -> String {
    match p {
        Ok(s) => unsafe {
            let t = s.to_string().unwrap_or_default();
            CoTaskMemFree(Some(s.0 as *const c_void));
            t
        },
        Err(e) => format!("<{:?}>", e.code()),
    }
}

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (dll, rest) = args.split_first().expect("használat: probe <dll> <fájlok...|@listafájl>");
    // @listafájl: soronként egy útvonal (sok elemnél, mert a parancssor hossza korlátos)
    let files: Vec<String> = rest.iter().flat_map(|a| match a.strip_prefix('@') {
        Some(list) => std::fs::read_to_string(list).unwrap_or_default().lines().map(str::to_string).collect(),
        None => vec![a.clone()],
    }).collect();
    unsafe {
        CoInitializeEx(None, COINIT_APARTMENTTHREADED).ok()?;
        let wdll: Vec<u16> = dll.encode_utf16().chain([0]).collect();
        let module = LoadLibraryW(PCWSTR(wdll.as_ptr()))?;
        let proc = GetProcAddress(module, s!("DllGetClassObject")).expect("nincs DllGetClassObject export");
        let get: GetClassObject = std::mem::transmute(proc);

        let mut factory: *mut c_void = std::ptr::null_mut();
        get(&CLSID_ZALAR, &IClassFactory::IID, &mut factory).ok()?;
        let factory = IClassFactory::from_raw(factory);
        let root: IExplorerCommand = factory.CreateInstance(None)?;

        // Ismeretlen CLSID-re hibát kell adnia
        let mut dummy: *mut c_void = std::ptr::null_mut();
        let bad = get(&GUID::zeroed(), &IClassFactory::IID, &mut dummy);
        println!("ismeretlen CLSID -> {:?} (CLASS_E_CLASSNOTAVAILABLE várt)", bad);

        let mut pidls: Vec<*const ITEMIDLIST> = Vec::new();
        for f in &files {
            let wf: Vec<u16> = f.replace('/', "\\").encode_utf16().chain([0]).collect();
            let item: IShellItem = SHCreateItemFromParsingName(PCWSTR(wf.as_ptr()), None)?;
            pidls.push(SHGetIDListFromObject(&item)? as *const _);
        }
        let arr = SHCreateShellItemArrayFromIDLists(&pidls)?;

        println!("gyökér: \"{}\"  flags={}  state={}  ikon={}", text(root.GetTitle(&arr)), root.GetFlags()?,
                 root.GetState(&arr, windows::Win32::Foundation::TRUE)?, text(root.GetIcon(&arr)));
        let en = root.EnumSubCommands()?;
        loop {
            let mut cmd = [None];
            let mut got = 0u32;
            let _ = en.Next(&mut cmd, Some(&mut got));
            if got == 0 {
                break;
            }
            let Some(c) = cmd[0].take() else { break };
            let state = c.GetState(&arr, windows::Win32::Foundation::TRUE)?;
            if state != 0 {
                continue; // rejtett menüpont
            }
            let title = text(c.GetTitle(&arr));
            let invoke = match std::env::var("ZALAR_SHELL_DRYRUN") {
                Ok(path) => {
                    let _ = std::fs::remove_file(&path);
                    c.Invoke(&arr, None)?;
                    std::fs::read_to_string(&path).unwrap_or_default().trim().to_string()
                }
                Err(_) => String::new(),
            };
            println!("  ▸ {title:<45} -> {invoke}");
        }
    }
    Ok(())
}
