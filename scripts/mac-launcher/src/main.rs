// PDF Remediator's own program window on the Mac (Contents/MacOS/pdf-remediator inside "PDF Remediator.app").
//
// It does on the Mac what scripts/windows-launcher does on Windows: it starts the private local service with the packaged Python
// (launch_portable.py --no-open), shows the service's page in a window of its own, and stops the service when that window closes
// (launch_portable.py --stop). The page is drawn by the Mac's own WebKit; no browser is involved. The window and the service end
// together: closing the window (or Quit) stops the service, and when the service stops (the page's Stop application button) the
// window closes.
//
// Where things are: the program and its runtime are in Contents/Resources/app, which is signed and never written to. The saved
// reviews are in ~/Library/Application Support/PDF Remediator, this account's alone (launch_portable.py makes it, mode 700). The window
// runs with umask 077, so everything it and the service make there is private to this account.
#![cfg(target_os = "macos")]
#![allow(unused_unsafe)]

use std::io::Read;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use objc2::rc::Retained;
use objc2::runtime::Sel;
use objc2::{sel, MainThreadMarker, MainThreadOnly};
use objc2_app_kit::{
    NSAlert, NSAlertStyle, NSApplication, NSApplicationActivationPolicy, NSMenu, NSMenuItem, NSSavePanel,
};
use objc2_foundation::{NSString, NSURL};
use tao::dpi::LogicalSize;
use tao::event::{Event, StartCause, WindowEvent};
use tao::event_loop::{ControlFlow, EventLoopBuilder};
use tao::platform::run_return::EventLoopExtRunReturn;
use tao::window::WindowBuilder;
use wry::{NewWindowResponse, WebViewBuilder};

const TITLE: &str = "PDF Remediator";
// Where this account's reviews are, as the person would type it (the real folder is data_folder()).
const DATA_FOLDER_SHOWN: &str = "~/Library/Application Support/PDF Remediator";
const OUTPUT_LIMIT: usize = 32768;
// NSAlertFirstButtonReturn and NSModalResponseOK.
const FIRST_BUTTON: isize = 1000;
const MODAL_OK: isize = 1;

fn data_folder() -> PathBuf {
    PathBuf::from(std::env::var_os("HOME").unwrap_or_default()).join("Library").join("Application Support").join("PDF Remediator")
}

fn review_folder() -> PathBuf {
    data_folder().join("output").join("review-app")
}

// Shows a Mac alert. With a second button, returns true when the person chose the first one. VoiceOver reads alerts as they appear.
fn message(text: &str, detail: &str, first: &str, second: Option<&str>, warning: bool) -> bool {
    let Some(mtm) = MainThreadMarker::new() else { return false };
    unsafe {
        let app = NSApplication::sharedApplication(mtm);
        app.setActivationPolicy(NSApplicationActivationPolicy::Regular);
        #[allow(deprecated)]
        app.activateIgnoringOtherApps(true);
        let alert = NSAlert::new(mtm);
        alert.setMessageText(&NSString::from_str(text));
        alert.setInformativeText(&NSString::from_str(detail));
        alert.setAlertStyle(if warning { NSAlertStyle::Warning } else { NSAlertStyle::Critical });
        alert.addButtonWithTitle(&NSString::from_str(first));
        if let Some(second) = second {
            alert.addButtonWithTitle(&NSString::from_str(second));
        }
        alert.runModal() == FIRST_BUTTON
    }
}

// Notes a problem in program-window.log beside the service's own log, so it can be found after the message is closed.
fn note_problem(text: &str) {
    let folder = review_folder();
    let log = folder.join("program-window.log");
    if !folder.is_dir() || std::fs::metadata(&log).map(|data| data.len() > 1_000_000).unwrap_or(false) {
        return;
    }
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH).map(|time| time.as_secs()).unwrap_or(0);
    let _ = std::fs::OpenOptions::new().create(true).append(true).mode(0o600).open(&log).and_then(|mut file| {
        std::io::Write::write_all(&mut file, format!("{stamp} (seconds since 1970) {}\n", text.replace('\n', " ")).as_bytes())
    });
}

fn could_not_open(text: &str) -> i32 {
    note_problem(text);
    message(
        "PDF Remediator could not open.",
        &format!("{text}\n\nYour saved reviews stay in place, in {DATA_FOLDER_SHOWN}."),
        "OK",
        None,
        false,
    );
    1
}

// Opens a web address in the person's own browser. Only http and https addresses are ever passed on.
fn open_outside(address: &str) {
    if (address.starts_with("https://") || address.starts_with("http://")) && !address.contains('\n') {
        let _ = Command::new("/usr/bin/open").arg("--").arg(address).stdin(Stdio::null()).spawn();
    }
}

// An address of the program's own private service, or a blob: address that service's page made.
fn is_own_address(address: &str, origin: &str) -> bool {
    address == origin || address.starts_with(&format!("{origin}/")) || address.starts_with(&format!("blob:{origin}/"))
}

fn keep_end(text: &mut Vec<u8>, more: &[u8]) {
    let room = OUTPUT_LIMIT.saturating_sub(text.len());
    text.extend_from_slice(&more[..more.len().min(room)]);
}

fn startup_error(detail: &str) -> String {
    let folder = review_folder();
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH).map(|time| time.as_nanos()).unwrap_or(0);
    let log = folder.join(format!("startup-error-{}-{stamp}.txt", std::process::id()));
    let saved = folder.is_dir()
        && std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o666)
            .open(&log)
            .and_then(|mut file| std::io::Write::write_all(&mut file, detail.as_bytes()))
            .is_ok();
    if saved {
        format!("The local workspace could not start.\n\nDetails were saved here:\n{}", log.display())
    } else {
        let short: String = detail.chars().take(600).collect();
        format!("The local workspace could not start.\n\n{short}")
    }
}

// Runs the packaged Python on launch_portable.py (argument: --no-open or --stop) and waits for it to finish. Python never writes
// into the signed app: -B and PYTHONDONTWRITEBYTECODE stop it saving compiled files, and the service it starts inherits that.
fn run_python(root: &Path, python: &Path, argument: &str, wait: Duration, slow: &str) -> Result<(), String> {
    let mut child = Command::new(python)
        .arg("-B")
        .arg("-s")
        .arg("-X")
        .arg("utf8")
        .arg(root.join("launch_portable.py"))
        .arg(argument)
        .current_dir(root)
        .env_remove("PYTHONHOME")
        .env_remove("PYTHONPATH")
        .env_remove("PYTHONSTARTUP")
        .env_remove("PYTHONPYCACHEPREFIX")
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONNOUSERSITE", "1")
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|error| startup_error(&format!("The packaged Python could not be started: {error}")))?;
    let mut readers = Vec::new();
    for mut stream in [child.stdout.take().map(|s| Box::new(s) as Box<dyn Read + Send>), child.stderr.take().map(|s| Box::new(s) as Box<dyn Read + Send>)]
        .into_iter()
        .flatten()
    {
        readers.push(std::thread::spawn(move || {
            let mut kept = Vec::new();
            let mut block = [0u8; 4096];
            while let Ok(count) = stream.read(&mut block) {
                if count == 0 {
                    break;
                }
                keep_end(&mut kept, &block[..count]);
            }
            kept
        }));
    }
    let deadline = Instant::now() + wait;
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(50)),
            Ok(None) => return Err(slow.to_string()),
            Err(error) => return Err(startup_error(&format!("Waiting for the packaged Python failed: {error}"))),
        }
    };
    let mut output = Vec::new();
    for reader in readers {
        if let Ok(kept) = reader.join() {
            keep_end(&mut output, &kept);
        }
    }
    if status.success() {
        Ok(())
    } else {
        Err(startup_error(&String::from_utf8_lossy(&output)))
    }
}

// The private address and process number that the service saved, accepted only if the address points at this computer's own service.
struct Session {
    url: String,
    origin: String,
    pid: i32,
}

fn json_value<'a>(text: &'a str, key: &str) -> Option<&'a str> {
    let after = &text[text.find(&format!("\"{key}\""))? + key.len() + 2..];
    let after = after.trim_start().strip_prefix(':')?.trim_start();
    if let Some(quoted) = after.strip_prefix('"') {
        Some(&quoted[..quoted.find('"')?])
    } else {
        Some(&after[..after.find(|c: char| !c.is_ascii_digit()).unwrap_or(after.len())])
    }
}

fn read_session() -> Option<Session> {
    let text = std::fs::read_to_string(review_folder().join(".private-session.json")).ok()?;
    let url = json_value(&text, "url")?.to_string();
    let rest = url.strip_prefix("http://127.0.0.1:")?;
    let (port, token) = rest.split_once("/#")?;
    let port_ok = !port.is_empty() && port.len() <= 5 && port.chars().all(|c| c.is_ascii_digit());
    let token_ok = (16..=128).contains(&token.len()) && token.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_');
    if !port_ok || !token_ok {
        return None;
    }
    let pid: i32 = json_value(&text, "pid")?.parse().ok()?;
    if pid <= 1 {
        return None;
    }
    Some(Session { origin: format!("http://127.0.0.1:{port}"), url, pid })
}

fn process_alive(pid: i32) -> bool {
    // Signal 0 only asks whether the process exists. The service always runs as this account, so a process of another account
    // (EPERM) is not it.
    unsafe { libc::kill(pid, 0) == 0 }
}

// One program window per account: a second start (the Mac normally prevents one) leaves at once. The lock is a file in the
// account's own Library, held for as long as this program runs; the Mac releases it when the program ends, however it ends.
fn first_instance() -> Option<std::fs::File> {
    std::env::var_os("HOME")?;
    let folder = data_folder();
    std::fs::create_dir_all(&folder).ok()?;
    let file = std::fs::OpenOptions::new().create(true).write(true).truncate(false).mode(0o600).open(folder.join("window.lock")).ok()?;
    use std::os::fd::AsRawFd;
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0 {
        Some(file)
    } else {
        None
    }
}

// Asks where to save a file the page offers (a result, a review record), with the Mac's own Save panel.
fn ask_where_to_save(suggested: &mut PathBuf) -> bool {
    let Some(mtm) = MainThreadMarker::new() else { return false };
    let name = suggested.file_name().map(|name| name.to_string_lossy().into_owned()).unwrap_or_else(|| "download".to_string());
    unsafe {
        let panel = NSSavePanel::savePanel(mtm);
        panel.setNameFieldStringValue(&NSString::from_str(&name));
        if let Some(home) = std::env::var_os("HOME") {
            let downloads = Path::new(&home).join("Downloads");
            if downloads.is_dir() {
                let url = NSURL::fileURLWithPath(&NSString::from_str(&downloads.to_string_lossy()));
                panel.setDirectoryURL(Some(&url));
            }
        }
        if panel.runModal() != MODAL_OK {
            return false;
        }
        let Some(url) = panel.URL() else { return false };
        let Some(path) = url.path() else { return false };
        *suggested = PathBuf::from(path.to_string());
    }
    true
}

fn menu_item(mtm: MainThreadMarker, title: &str, action: Option<Sel>, key: &str) -> Retained<NSMenuItem> {
    unsafe {
        NSMenuItem::initWithTitle_action_keyEquivalent(
            NSMenuItem::alloc(mtm),
            &NSString::from_str(title),
            action,
            &NSString::from_str(key),
        )
    }
}

// The menu bar: Quit and Close go through the window's own close (so unsaved changes are asked about and the service stops); the
// Edit menu gives the page Copy, Paste and the rest, with their usual keys; the Window menu has Minimize and Zoom.
fn install_menus() {
    let Some(mtm) = MainThreadMarker::new() else { return };
    unsafe {
        let bar = NSMenu::new(mtm);
        let menus: [(&str, Vec<(&str, Option<Sel>, &str)>); 3] = [
            (
                TITLE,
                vec![
                    ("Hide PDF Remediator", Some(sel!(hide:)), "h"),
                    ("Quit PDF Remediator", Some(sel!(performClose:)), "q"),
                ],
            ),
            (
                "Edit",
                vec![
                    ("Undo", Some(sel!(undo:)), "z"),
                    ("Redo", Some(sel!(redo:)), "Z"),
                    ("Cut", Some(sel!(cut:)), "x"),
                    ("Copy", Some(sel!(copy:)), "c"),
                    ("Paste", Some(sel!(paste:)), "v"),
                    ("Select All", Some(sel!(selectAll:)), "a"),
                ],
            ),
            (
                "Window",
                vec![
                    ("Minimize", Some(sel!(performMiniaturize:)), "m"),
                    ("Zoom", Some(sel!(performZoom:)), ""),
                    ("Close", Some(sel!(performClose:)), "w"),
                ],
            ),
        ];
        for (title, items) in menus {
            let top = menu_item(mtm, title, None, "");
            let menu = NSMenu::initWithTitle(NSMenu::alloc(mtm), &NSString::from_str(title));
            for (label, action, key) in items {
                menu.addItem(&menu_item(mtm, label, action, key));
            }
            top.setSubmenu(Some(&menu));
            bar.addItem(&top);
        }
        let app = NSApplication::sharedApplication(mtm);
        app.setMainMenu(Some(&bar));
    }
}

enum Note {
    CloseAnswer(u32, bool),
    ServiceEnded,
}

fn main() {
    std::process::exit(run());
}

fn run() -> i32 {
    // Everything this program and the service it starts make is readable by this account only.
    unsafe {
        libc::umask(0o077);
    }
    // The Mac passes -psn_... to programs started by the Finder on old systems; nothing else is expected.
    if std::env::args().skip(1).any(|argument| !argument.starts_with("-psn_")) {
        return could_not_open("Open PDF Remediator without command-line arguments.");
    }
    let root = match std::env::current_exe()
        .ok()
        .and_then(|program| program.parent().and_then(Path::parent).map(|contents| contents.join("Resources").join("app")))
    {
        Some(root) => root,
        None => return could_not_open("The program could not find its own folder."),
    };
    let python = root.join("runtime").join("python").join("bin").join("python3");
    if !python.is_file() || !root.join("local-runtime.toml").is_file() || !root.join("launch_portable.py").is_file() {
        return could_not_open("This copy of the app is incomplete. Drag a fresh copy from the disk image to Applications.");
    }
    let Some(_instance) = first_instance() else { return 0 };

    let slow = "The local workspace did not finish opening. Check application.log in ~/Library/Application Support/PDF Remediator/output/review-app before trying again. Saved work stays in place.";
    if let Err(problem) = run_python(&root, &python, "--no-open", Duration::from_secs(60), slow) {
        return could_not_open(&problem);
    }
    let session = match read_session() {
        Some(session) => session,
        None => return could_not_open("The local workspace started, but its address could not be read. Check application.log in ~/Library/Application Support/PDF Remediator/output/review-app."),
    };
    if !process_alive(session.pid) {
        return could_not_open("The local workspace stopped before its window opened. Check application.log in ~/Library/Application Support/PDF Remediator/output/review-app.");
    }

    let mut events = EventLoopBuilder::<Note>::with_user_event().build();
    let proxy = events.create_proxy();
    let window = match WindowBuilder::new()
        .with_title(TITLE)
        .with_inner_size(LogicalSize::new(1280.0, 860.0))
        .with_min_inner_size(LogicalSize::new(720.0, 520.0))
        .with_visible(false)
        .build(&events)
    {
        Ok(window) => window,
        Err(error) => return could_not_open(&format!("Its window could not be made: {error}")),
    };
    let origin = session.origin.clone();
    let navigation_origin = session.origin.clone();
    let built = WebViewBuilder::new()
        .with_url(&session.url)
        .with_focused(true)
        // Only the program's own pages (and the files they hand over as blob: addresses) are shown in this window. Links to other web
        // sites (help pages, licences) open in the person's own browser; any other kind of address (file:, data: and so on) is refused.
        .with_navigation_handler(move |address| {
            if is_own_address(&address, &navigation_origin) || address == "about:blank" {
                true
            } else {
                open_outside(&address);
                false
            }
        })
        .with_new_window_req_handler(move |address, _features| {
            if is_own_address(&address, &origin) {
                NewWindowResponse::Allow
            } else {
                open_outside(&address);
                NewWindowResponse::Deny
            }
        })
        .with_download_started_handler(move |_address, path| ask_where_to_save(path))
        .build(&window);
    let webview = match built {
        Ok(webview) => webview,
        Err(error) => {
            let _ = run_python(&root, &python, "--stop", Duration::from_secs(20), "");
            return could_not_open(&format!("Its window could not show the workspace: {error}"));
        }
    };
    window.set_visible(true);
    window.set_focus();

    // When the service ends (the page's Stop application button, or anything else), the window closes too.
    let ended = proxy.clone();
    let service = session.pid;
    std::thread::spawn(move || {
        while process_alive(service) {
            std::thread::sleep(Duration::from_millis(500));
        }
        let _ = ended.send_event(Note::ServiceEnded);
    });

    let mut asking = false;
    let mut question = 0u32;
    events.run_return(|event, _, control_flow| {
        *control_flow = ControlFlow::Wait;
        match event {
            Event::NewEvents(StartCause::Init) => install_menus(),
            Event::WindowEvent { event: WindowEvent::CloseRequested, .. } if !asking => {
                // A review with changes that are not saved asks first.
                asking = true;
                question += 1;
                let asked = question;
                let answer = proxy.clone();
                let late = proxy.clone();
                let script = "(typeof reviewHasUnsavedFields==='function'&&reviewHasUnsavedFields())?'unsaved':'clean'";
                if webview
                    .evaluate_script_with_callback(script, move |result| {
                        let _ = answer.send_event(Note::CloseAnswer(asked, result.contains("unsaved")));
                    })
                    .is_err()
                {
                    *control_flow = ControlFlow::Exit;
                }
                // A page that does not answer does not keep the window open.
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_secs(3));
                    let _ = late.send_event(Note::CloseAnswer(asked, false));
                });
            }
            Event::UserEvent(Note::CloseAnswer(asked, unsaved)) if asking && asked == question => {
                // Cancel is the first button, so Return keeps the window open, as No did on Windows.
                let close = !unsaved
                    || !message(
                        "The open review has changes that are not saved.",
                        "Close PDF Remediator anyway? Those changes will be lost.",
                        "Cancel",
                        Some("Close Anyway"),
                        true,
                    );
                if close {
                    window.set_visible(false);
                    *control_flow = ControlFlow::Exit;
                } else {
                    asking = false;
                }
            }
            Event::UserEvent(Note::ServiceEnded) => {
                note_problem("The local service ended, so the window closed with it.");
                window.set_visible(false);
                *control_flow = ControlFlow::Exit;
            }
            Event::WindowEvent { event: WindowEvent::Destroyed, .. } => *control_flow = ControlFlow::Exit,
            _ => {}
        }
    });
    drop(webview);
    drop(window);
    // The window is closed: stop the service the way the Stop application button does. Failing here is not worth an alert.
    let _ = run_python(&root, &python, "--stop", Duration::from_secs(20), "");
    0
}
