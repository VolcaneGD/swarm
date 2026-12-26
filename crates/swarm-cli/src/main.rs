use std::io;
use swarm_cli::{Command, OutputFormat, parse_args};

fn main() {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let mut stdin = io::stdin().lock();
    match parse_args(&args, &mut stdin) {
        Ok(Command::Remote(path)) => {
            if let Err(err) = swarm_cli::remote::serve(&path) {
                eprintln!("Remote listener stopped: {}", err.kind());
                std::process::exit(8);
            }
        }
        Ok(Command::Help) => {
            print!("{}", swarm_cli::help_text());
        }
        Ok(Command::Version) => {
            println!("swarm {}", env!("CARGO_PKG_VERSION"));
        }
        Ok(Command::OpenBot { settings, args }) => {
            let script = if settings {
                "settings.py"
            } else {
                "reactions.py"
            };
            let mut path = std::env::current_exe()
                .expect("Cannot locate the Swarm executable")
                .with_file_name("integrations")
                .join("openbot")
                .join(script);
            if cfg!(debug_assertions) && !path.is_file() {
                path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                    .join("../../integrations/openbot")
                    .join(script);
            }
            if !path.is_file() {
                eprintln!("Swarm OpenBot integration is missing from this installation.");
                std::process::exit(2);
            }
            match std::process::Command::new("python")
                .args(["-E", "-s", "-B", "-X", "utf8"])
                .arg(path)
                .args(args)
                .status()
            {
                Ok(status) => std::process::exit(status.code().unwrap_or(1)),
                Err(error) => {
                    eprintln!("Could not start Python 3.10+ for Swarm OpenBot: {error}");
                    std::process::exit(2);
                }
            }
        }
        Ok(Command::RuntimeStatus { data_dir, format }) => {
            match swarm_runtime::lifecycle::status(&data_dir) {
                Ok(data) => {
                    let mut stdout = io::stdout().lock();
                    if swarm_cli::emit_result(format, "runtime.status", &data, &mut stdout).is_err()
                    {
                        std::process::exit(8);
                    }
                }
                Err(error) => {
                    let mut stdout = io::stdout().lock();
                    let mut stderr = io::stderr().lock();
                    let _ = swarm_cli::emit_error(format, &error, &mut stdout, &mut stderr);
                    std::process::exit(error.exit_code);
                }
            }
        }
        Ok(Command::HealthCheck {
            data_dir,
            format,
            alias,
            project,
        }) => match swarm_cli::health_check(&data_dir, alias.as_deref(), project.as_deref()) {
            Ok(data) => {
                if swarm_cli::emit_result(format, "health.check", &data, &mut io::stdout().lock())
                    .is_err()
                {
                    std::process::exit(8);
                }
            }
            Err(error) => {
                let _ = swarm_cli::emit_error(
                    format,
                    &error,
                    &mut io::stdout().lock(),
                    &mut io::stderr().lock(),
                );
                std::process::exit(error.exit_code);
            }
        },
        Ok(Command::BugReport {
            data_dir,
            format,
            action,
            report_file,
        }) => match swarm_cli::execute_bug_report(&data_dir, &action, report_file.as_deref()) {
            Ok((operation, data)) => {
                if swarm_cli::emit_result(format, &operation, &data, &mut io::stdout().lock())
                    .is_err()
                {
                    std::process::exit(8);
                }
            }
            Err(error) => {
                let _ = swarm_cli::emit_error(
                    format,
                    &error,
                    &mut io::stdout().lock(),
                    &mut io::stderr().lock(),
                );
                std::process::exit(error.exit_code);
            }
        },
        Ok(Command::Request(spec)) => {
            let format = spec.format;
            let result = swarm_cli::execute(spec);
            match result {
                Ok((operation, data)) => {
                    let mut stdout = io::stdout().lock();
                    if swarm_cli::emit_result(format, &operation, &data, &mut stdout).is_err() {
                        std::process::exit(8);
                    }
                }
                Err(error) => {
                    let mut stdout = io::stdout().lock();
                    let mut stderr = io::stderr().lock();
                    let _ = swarm_cli::emit_error(format, &error, &mut stdout, &mut stderr);
                    std::process::exit(error.exit_code);
                }
            }
        }
        Err(error) => {
            let format = if args
                .windows(2)
                .any(|pair| pair[0] == "--format" && pair[1] == "json")
            {
                OutputFormat::Json
            } else {
                OutputFormat::Markdown
            };
            let mut stdout = io::stdout().lock();
            let mut stderr = io::stderr().lock();
            let _ = swarm_cli::emit_error(format, &error, &mut stdout, &mut stderr);
            std::process::exit(error.exit_code);
        }
    }
}
