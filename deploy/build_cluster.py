#!/usr/bin/env python3
import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import yaml
except ImportError as exc:
    raise SystemExit(
        "PyYAML is required. Install with: python3 -m pip install pyyaml"
    ) from exc


PLACEHOLDER_RE = re.compile(r"\$\{([^}]+)\}")
CLICKHOUSE_SET_RE = re.compile(
    r"\{\{\s*set\s+(\S+)\s+line\s+(\d+)\s+\"([^\"]+)\"\s*\}\}"
)
NO_PLACEHOLDER_REPLACEMENTS = {"clickhouse", "foundationdb"}
SKIP_IMAGE_REMOVAL = {"clickhouse", "foundationdb"}


@dataclass
class DeploymentStep:
    name: str
    host: str
    container_name: str
    image: str
    docker_run_cmd: str
    replacements: List[Tuple[str, str, str]]
    config_cmds: List[str]
    start_cmds: List[str]


@dataclass
class TeardownStep:
    host: str
    custom_cmds: List[str]
    container_cmds: List[str]
    image_cmds: List[str]


@dataclass
class InitStep:
    target: str
    host: str
    container_name: str
    command: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a 3fs cluster from deploy/config.yaml"
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to deployment YAML config (default: deploy/config.yaml next to this script)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print all actions without executing",
    )
    parser.add_argument(
        "--only",
        nargs="*",
        default=[],
        help="Optional deployment names to run (e.g. clickhouse storage)",
    )
    parser.add_argument(
        "--teardown",
        action="store_true",
        help="Tear down cluster: remove containers (and optional extra teardown commands)",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="Run init phase only (expects cluster/containers already running)",
    )
    parser.add_argument(
        "--remove-images",
        action="store_true",
        help="When used with --teardown, also remove docker images (except skipped ones)",
    )
    return parser.parse_args()


def resolve_config_path(config_arg: Optional[str], script_dir: Path) -> Path:
    if not config_arg:
        return (script_dir / "config.yaml").resolve()

    candidate = Path(config_arg)
    if candidate.is_absolute():
        return candidate.resolve()

    # Prefer explicit path from caller CWD, then fallback to script-relative.
    cwd_path = candidate.resolve()
    if cwd_path.exists():
        return cwd_path

    return (script_dir / candidate).resolve()


def load_config(config_path: Path) -> Dict[str, Any]:
    raw = config_path.read_text(encoding="utf-8")
    # yaml treats `{{...}}` as a flow mapping key; normalize these entries to strings.
    def _quote_set_expr(match: re.Match[str]) -> str:
        expr = match.group(2).replace("'", "''")
        return f"{match.group(1)}'{expr}'"

    normalized = re.sub(
        r"^(\s*-\s*)(\{\{.*\}\})\s*$",
        _quote_set_expr,
        raw,
        flags=re.MULTILINE,
    )
    return yaml.safe_load(normalized)


def run_cmd(command: str, dry_run: bool) -> None:
    print(f"$ {command}")
    if dry_run:
        return
    proc = subprocess.run(command, shell=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Command failed (exit={proc.returncode}): {command}")


def as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def decode_line_replacement(value: str) -> str:
    parts = value.strip().split(maxsplit=1)
    if len(parts) == 2 and parts[0] == "tcp_port":
        return f"<tcp_port>{parts[1]}</tcp_port>"
    return value


def wrap_ssh(host: str, command: str) -> str:
    return f"ssh {shlex.quote(host)} {shlex.quote(command)}"


def wrap_remote_background(remote_cmd: str, label: str) -> str:
    _ = label
    return f"{remote_cmd} &"


def background_docker_exec_with_container_logs(container_name: str, inner_cmd: str) -> str:
    wrapped = (
        f"{inner_cmd} >> /dev/stdout 2>> /dev/stderr < /dev/null &"
    )
    return (
        f"docker exec {shlex.quote(container_name)} bash -lc "
        + shlex.quote(wrapped)
    )


def base_deploy_name(step_name: str) -> str:
    if "[" in step_name:
        return step_name.split("[", 1)[0]
    return step_name


def should_apply_placeholder_replacements(step_name: str) -> bool:
    return base_deploy_name(step_name) not in NO_PLACEHOLDER_REPLACEMENTS


def should_background_start(step_name: str) -> bool:
    _ = step_name
    return True


def get_path_value(
    root: Dict[str, Any],
    path: str,
    storage_instance: Optional[Dict[str, Any]] = None,
) -> Any:
    raw = path.strip()
    if raw.startswith("$"):
        raw = raw[1:]
    if raw.startswith("."):
        raw = raw[1:]
    parts = [p for p in raw.split(".") if p]

    # Compatibility fallback for global.images.<service> resolving to global.images.3fs.
    if (
        len(parts) == 3
        and parts[0] == "global"
        and parts[1] == "images"
        and parts[2] not in root.get("global", {}).get("images", {})
        and "3fs" in root.get("global", {}).get("images", {})
    ):
        parts[2] = "3fs"

    # Compatibility fallback for storage mounts typo in config placeholders.
    if parts == ["global", "nodes", "storage", "instances", "mounts"]:
        parts = ["global", "nodes", "storage", "mounts"]

    cur: Any = root
    i = 0
    while i < len(parts):
        key = parts[i]
        if key == "i":
            if storage_instance is None:
                raise KeyError(f"Path {path} requires a storage instance context")
            cur = storage_instance
            i += 1
            continue

        # Resolve "instances[i]" token format.
        m = re.fullmatch(r"(\w+)\[(.+)\]", key)
        if m:
            arr_name, idx_expr = m.group(1), m.group(2)
            if not isinstance(cur, dict) or arr_name not in cur:
                raise KeyError(f"Unknown path segment '{arr_name}' in {path}")
            arr = cur[arr_name]
            if not isinstance(arr, list):
                raise KeyError(f"Segment '{arr_name}' is not a list in {path}")
            if idx_expr == "i":
                if storage_instance is None:
                    raise KeyError(f"Path {path} requires storage instance index i")
                if storage_instance not in arr:
                    # If not same object identity, try by node_id.
                    sid = storage_instance.get("node_id")
                    idx = next(
                        (j for j, item in enumerate(arr) if item.get("node_id") == sid),
                        None,
                    )
                    if idx is None:
                        raise KeyError(f"Could not map storage instance for {path}")
                    cur = arr[idx]
                else:
                    cur = storage_instance
            else:
                cur = arr[int(idx_expr)]
            i += 1
            continue

        if not isinstance(cur, dict) or key not in cur:
            if isinstance(cur, dict) and key == "port" and "listen_port" in cur:
                cur = cur["listen_port"]
                i += 1
                continue
            raise KeyError(f"Unknown path segment '{key}' in {path}")
        cur = cur[key]
        i += 1
    return cur


def render_placeholder_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        rendered = []
        for item in value:
            if isinstance(item, str):
                rendered.append(json.dumps(item))
            else:
                rendered.append(str(item))
        return "[" + ", ".join(rendered) + "]"
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True)
    return str(value)


def escape_sed_pattern(value: str) -> str:
    # sed uses basic regular expressions by default; escape only BRE metacharacters.
    # Keep braces unescaped so placeholders like ${...} remain valid literals.
    escaped = value
    escaped = escaped.replace("\\", r"\\")
    escaped = escaped.replace(".", r"\.")
    escaped = escaped.replace("^", r"\^")
    escaped = escaped.replace("$", r"\$")
    escaped = escaped.replace("*", r"\*")
    escaped = escaped.replace("[", r"\[")
    escaped = escaped.replace("]", r"\]")
    escaped = escaped.replace("|", r"\|")
    return escaped


def resolve_placeholders(
    text: str,
    root: Dict[str, Any],
    storage_instance: Optional[Dict[str, Any]] = None,
    extras: Optional[Dict[str, str]] = None,
) -> str:
    extras = extras or {}

    def repl(match: re.Match[str]) -> str:
        inner = match.group(1)
        if inner in extras:
            return extras[inner]
        value = get_path_value(root, inner, storage_instance=storage_instance)
        return render_placeholder_value(value)

    rendered = PLACEHOLDER_RE.sub(repl, text)
    for key, val in extras.items():
        rendered = rendered.replace("{" + key + "}", val)
    return rendered


def collect_conf_placeholders(conf_root: Path) -> Dict[Path, List[str]]:
    result: Dict[Path, List[str]] = {}
    for file_path in sorted(conf_root.rglob("*")):
        if not file_path.is_file():
            continue
        content = file_path.read_text(encoding="utf-8", errors="ignore")
        keys = []
        for m in PLACEHOLDER_RE.finditer(content):
            key = m.group(1)
            if key not in keys:
                keys.append(key)
        if keys:
            result[file_path] = keys
    return result


def build_container_name(base_args: str, deploy_name: str, suffix: str) -> str:
    m = re.search(r"--name(?:=|\s+)([^\s]+)", base_args)
    if m:
        return f"{m.group(1)}-{suffix}" if deploy_name == "storage" else m.group(1)
    fallback = f"3fs-{deploy_name}"
    return f"{fallback}-{suffix}" if deploy_name == "storage" else fallback


def ensure_named_docker_args(base_args: str, container_name: str) -> str:
    if re.search(r"--name(?:=|\s+)[^\s]+", base_args):
        # Normalize any --name format to --name=<container_name>.
        updated = re.sub(
            r"--name(?:=|\s+)[^\s]+",
            f"--name={container_name}",
            base_args,
            count=1,
        )
    else:
        updated = f"--name={container_name} {base_args}".strip()

    # Always run containers detached so deployment can proceed.
    if not re.search(r"(^|\s)-[A-Za-z]*d[A-Za-z]*(\s|$)|--detach(\s|$)", updated):
        updated = f"{updated} -d".strip()
    return updated


def build_replacement_commands(
    host: str,
    container_name: str,
    conf_map: Dict[Path, List[str]],
    root_cfg: Dict[str, Any],
    project_root: Path,
    storage_instance: Optional[Dict[str, Any]],
) -> List[Tuple[str, str, str, str]]:
    cmds: List[Tuple[str, str, str, str]] = []
    extras = {"project_root": str(project_root)}
    for local_file, keys in conf_map.items():
        rel = local_file.relative_to(project_root / "distro" / "conf").as_posix()
        container_file = f"/opt/3fs/conf/{rel}"
        for key in keys:
            try:
                replacement = render_placeholder_value(
                    get_path_value(root_cfg, key, storage_instance=storage_instance)
                )
            except KeyError:
                if "instances[i]" in key and storage_instance is None:
                    continue
                # Keep unresolved placeholders untouched but surface it in dry-run output.
                replacement = "<UNRESOLVED>"
            old = "${" + key + "}"
            if replacement == "<UNRESOLVED>":
                cmds.append((container_file, old, replacement, ""))
                continue

            old_escaped = escape_sed_pattern(old)
            new_escaped = replacement.replace("\\", r"\\").replace("&", r"\&").replace(
                "|", r"\|"
            )
            cmd = (
                f"docker exec {shlex.quote(container_name)} bash -lc "
                + shlex.quote(
                    f"sed -i 's|{old_escaped}|{new_escaped}|g' "
                    f"{shlex.quote(container_file)}"
                )
            )
            cmds.append((container_file, old, replacement, wrap_ssh(host, cmd)))

    return cmds


def normalize_container_exec(
    host: str,
    container_name: str,
    raw_cmd: str,
    root_cfg: Dict[str, Any],
    project_root: Path,
    storage_instance: Optional[Dict[str, Any]],
    run_in_background: bool = False,
) -> str:
    cmd = resolve_placeholders(
        raw_cmd,
        root_cfg,
        storage_instance=storage_instance,
        extras={"project_root": str(project_root)},
    )
    set_match = CLICKHOUSE_SET_RE.fullmatch(cmd.strip())
    if set_match:
        file_path, line_no, value = set_match.groups()
        if file_path == "/etc/clickhouse-server/config.xml" and value.strip() == "tcp_port 19000":
            inner = (
                "sed -i 's|<tcp_port>9000</tcp_port>|<tcp_port>19000</tcp_port>|g' "
                "/etc/clickhouse-server/config.xml"
            )
            remote_cmd = f"docker exec {shlex.quote(container_name)} bash -lc {shlex.quote(inner)}"
            if run_in_background:
                remote_cmd = background_docker_exec_with_container_logs(
                    container_name, inner
                )
            return wrap_ssh(host, remote_cmd)

        xml_value = decode_line_replacement(value)
        escaped = xml_value.replace("/", r"\/")
        inner = f"sed -i '{line_no}s|.*|{escaped}|' {file_path}"
        remote_cmd = f"docker exec {shlex.quote(container_name)} bash -lc {shlex.quote(inner)}"
        if run_in_background:
            remote_cmd = background_docker_exec_with_container_logs(
                container_name, inner
            )
        return wrap_ssh(host, remote_cmd)

    if cmd.strip().startswith("docker "):
        remote_cmd = cmd
        if run_in_background:
            if re.match(r"^\s*docker\s+cp\b", remote_cmd):
                return wrap_ssh(host, remote_cmd)
            if re.match(r"^\s*docker\s+exec\s+([^\s]+)\s+bash\s+-lc\s+(.+)$", remote_cmd):
                # Keep already-built docker exec commands non-blocking while preserving logs.
                m = re.match(r"^\s*docker\s+exec\s+([^\s]+)\s+bash\s+-lc\s+(.+)$", remote_cmd)
                assert m is not None
                c_name = m.group(1)
                quoted_inner = m.group(2)
                inner = shlex.split(quoted_inner)[0] if shlex.split(quoted_inner) else ""
                remote_cmd = background_docker_exec_with_container_logs(c_name, inner)
            else:
                remote_cmd = wrap_remote_background(remote_cmd, container_name)
        return wrap_ssh(host, remote_cmd)

    remote_cmd = (
        f"docker exec {shlex.quote(container_name)} bash -lc "
        + shlex.quote(cmd)
    )
    if run_in_background:
        remote_cmd = background_docker_exec_with_container_logs(container_name, cmd)
    return wrap_ssh(host, remote_cmd)


def make_steps(config: Dict[str, Any], project_root: Path, only: List[str]) -> List[DeploymentStep]:
    conf_map = collect_conf_placeholders(project_root / "distro" / "conf")
    steps: List[DeploymentStep] = []
    deploys = config.get("deployment", [])
    only_set = set(only)

    for deploy in deploys:
        name = deploy["name"]
        if only_set and name not in only_set:
            continue

        # Resolve image and docker args at deployment level.
        image = resolve_placeholders(str(deploy.get("image", "")), config)
        docker_args_raw = resolve_placeholders(str(deploy.get("docker_args", "")), config)
        node_obj = (
            get_path_value(
                config,
                (re.search(r"\$\{([^}]+)\}", str(deploy.get("node", ""))) or [None, ""])[1],
            )
            if "${" in str(deploy.get("node", ""))
            else deploy.get("node", {})
        )

        config_items = as_list(deploy.get("config"))
        start_items = as_list(deploy.get("start"))

        if name == "storage":
            instances = get_path_value(config, "global.nodes.storage.instances")
            for idx, inst in enumerate(instances):
                host = str(inst.get("host", inst.get("ip", "")))
                if not host:
                    raise KeyError("storage instance is missing both 'host' and 'ip'")
                suffix = str(inst.get("node_id", idx))
                container_name = build_container_name(docker_args_raw, name, suffix)
                args_named = ensure_named_docker_args(docker_args_raw, container_name)
                docker_run = wrap_ssh(host, f"docker run {args_named} {image}")
                rep_cmds = []
                if should_apply_placeholder_replacements(name):
                    rep_cmds = build_replacement_commands(
                        host, container_name, conf_map, config, project_root, inst
                    )
                replacements = [(f, old, new) for f, old, new, _cmd in rep_cmds]
                config_cmds = [
                    normalize_container_exec(
                        host, container_name, c, config, project_root, inst
                    )
                    for c in config_items
                ]
                start_cmds = [
                    normalize_container_exec(
                        host,
                        container_name,
                        c,
                        config,
                        project_root,
                        inst,
                        run_in_background=should_background_start(name),
                    )
                    for c in start_items
                ]
                steps.append(
                    DeploymentStep(
                        name=f"{name}[{idx}]",
                        host=host,
                        container_name=container_name,
                        image=image,
                        docker_run_cmd=docker_run,
                        replacements=replacements,
                        config_cmds=config_cmds,
                        start_cmds=start_cmds,
                    )
                )
            continue

        host = str(node_obj.get("host", node_obj.get("ip", ""))) if isinstance(node_obj, dict) else ""
        if not host:
            raise KeyError(f"deployment '{name}' is missing node host/ip")
        container_name = build_container_name(docker_args_raw, name, suffix=name)
        args_named = ensure_named_docker_args(docker_args_raw, container_name)
        docker_run = wrap_ssh(host, f"docker run {args_named} {image}")
        rep_cmds = []
        if should_apply_placeholder_replacements(name):
            rep_cmds = build_replacement_commands(
                host, container_name, conf_map, config, project_root, None
            )
        replacements = [(f, old, new) for f, old, new, _cmd in rep_cmds]
        config_cmds = [
            normalize_container_exec(host, container_name, c, config, project_root, None)
            for c in config_items
        ]
        start_cmds = [
            normalize_container_exec(
                host,
                container_name,
                c,
                config,
                project_root,
                None,
                run_in_background=should_background_start(name),
            )
            for c in start_items
        ]

        # Enforce clickhouse tcp_port change even if config.yaml changes later.
        if name == "clickhouse":
            fix_cmd = (
                f"docker exec {shlex.quote(container_name)} bash -lc "
                + shlex.quote(
                    "sed -i 's|<tcp_port>9000</tcp_port>|<tcp_port>19000</tcp_port>|g' "
                    "/etc/clickhouse-server/config.xml"
                )
            )
            fix_cmd = wrap_ssh(host, fix_cmd)
            has_existing_clickhouse_fix = any(
                "/etc/clickhouse-server/config.xml" in cmd and "155" in cmd
                for cmd in config_cmds
            )
            if not has_existing_clickhouse_fix and fix_cmd not in config_cmds:
                config_cmds.insert(0, fix_cmd)

        steps.append(
            DeploymentStep(
                name=name,
                host=host,
                container_name=container_name,
                image=image,
                docker_run_cmd=docker_run,
                replacements=replacements,
                config_cmds=config_cmds,
                start_cmds=start_cmds,
            )
        )
    return steps


def print_dry_run(steps: Iterable[DeploymentStep]) -> None:
    for step in steps:
        print(
            f"\n=== deployment: {step.name} (host={step.host}, container={step.container_name}) ==="
        )
        print("docker run:")
        print(f"  - {step.docker_run_cmd}")
        print("placeholder replacements:")
        for file_path, old, new in step.replacements:
            print(f"  - {file_path}: {old} -> {new}")
        print("config commands:")
        if step.config_cmds:
            for cmd in step.config_cmds:
                print(f"  - {cmd}")
        else:
            print("  - <none>")
        print("start commands:")
        if step.start_cmds:
            for cmd in step.start_cmds:
                print(f"  - {cmd}")
        else:
            print("  - <none>")


def make_init_steps(
    steps: Iterable[DeploymentStep],
    config: Dict[str, Any],
    project_root: Path,
) -> List[InitStep]:
    init_cfg = config.get("init", [])
    all_steps = list(steps)
    init_steps: List[InitStep] = []

    for item in init_cfg:
        target = str(item.get("target", "")).strip()
        if not target:
            continue
        commands = as_list(item.get("commands"))
        if not commands:
            continue

        matched = [
            s for s in all_steps if base_deploy_name(s.name) == target or s.name == target
        ]
        if not matched:
            raise KeyError(f"init target '{target}' does not match any deployed container")

        for step in matched:
            storage_inst = None
            if step.name.startswith("storage["):
                idx = int(step.name[step.name.find("[") + 1 : step.name.find("]")])
                storage_inst = get_path_value(config, "global.nodes.storage.instances")[idx]

            resolved_cmds = [
                resolve_placeholders(
                    cmd,
                    config,
                    storage_instance=storage_inst,
                    extras={"project_root": str(project_root)},
                )
                for cmd in commands
            ]
            script = "set -e\n" + "\n".join(resolved_cmds)
            remote_cmd = (
                f"docker exec {shlex.quote(step.container_name)} bash -lc "
                + shlex.quote(script)
            )
            init_steps.append(
                InitStep(
                    target=step.name,
                    host=step.host,
                    container_name=step.container_name,
                    command=wrap_ssh(step.host, remote_cmd),
                )
            )
    return init_steps


def print_init_dry_run(init_steps: Iterable[InitStep]) -> None:
    steps = list(init_steps)
    if not steps:
        print("\n=== init ===")
        print("  - <none>")
        return
    for step in steps:
        print(
            f"\n=== init target: {step.target} (host={step.host}, container={step.container_name}) ==="
        )
        print(f"  - {step.command}")


def execute_init(init_steps: Iterable[InitStep], dry_run: bool) -> None:
    for step in init_steps:
        print(f"\n### Running init target: {step.target}")
        run_cmd(step.command, dry_run=dry_run)


def make_teardown_steps(
    steps: Iterable[DeploymentStep],
    config: Dict[str, Any],
    project_root: Path,
    remove_images: bool,
) -> List[TeardownStep]:
    teardown_cfg = config.get("teardown", [])
    teardown_by_name: Dict[str, List[str]] = {}
    for item in teardown_cfg:
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        teardown_by_name[name] = as_list(item.get("commands"))

    host_to_containers: Dict[str, List[str]] = {}
    host_to_images: Dict[str, List[str]] = {}
    host_to_custom_cmds: Dict[str, List[str]] = {}
    seen_container: Dict[str, set] = {}
    seen_image: Dict[str, set] = {}
    seen_custom_cmd: Dict[str, set] = {}

    for step in reversed(list(steps)):
        host = step.host
        if host not in host_to_containers:
            host_to_containers[host] = []
            host_to_images[host] = []
            host_to_custom_cmds[host] = []
            seen_container[host] = set()
            seen_image[host] = set()
            seen_custom_cmd[host] = set()

        if step.container_name not in seen_container[host]:
            host_to_containers[host].append(step.container_name)
            seen_container[host].add(step.container_name)
        if (
            remove_images
            and base_deploy_name(step.name) not in SKIP_IMAGE_REMOVAL
            and step.image not in seen_image[host]
        ):
            host_to_images[host].append(step.image)
            seen_image[host].add(step.image)

        deploy_name = base_deploy_name(step.name)
        custom_cmd_templates = teardown_by_name.get(deploy_name, [])
        if custom_cmd_templates:
            storage_inst = None
            if deploy_name == "storage" and step.name.startswith("storage["):
                idx = int(step.name[step.name.find("[") + 1 : step.name.find("]")])
                storage_inst = get_path_value(config, "global.nodes.storage.instances")[idx]
            for template in custom_cmd_templates:
                resolved = resolve_placeholders(
                    template,
                    config,
                    storage_instance=storage_inst,
                    extras={"project_root": str(project_root)},
                )
                if resolved not in seen_custom_cmd[host]:
                    host_to_custom_cmds[host].append(wrap_ssh(host, resolved))
                    seen_custom_cmd[host].add(resolved)

    teardown_steps: List[TeardownStep] = []
    for host in host_to_containers:
        container_cmds = [
            wrap_ssh(
                host,
                f"docker rm -f {shlex.quote(container)} >/dev/null 2>&1 || true",
            )
            for container in host_to_containers[host]
        ]
        image_cmds = [
            wrap_ssh(
                host,
                f"docker image rm -f {shlex.quote(image)} >/dev/null 2>&1 || true",
            )
            for image in host_to_images[host]
        ]
        teardown_steps.append(
            TeardownStep(
                host=host,
                custom_cmds=host_to_custom_cmds.get(host, []),
                container_cmds=container_cmds,
                image_cmds=image_cmds,
            )
        )
    return teardown_steps


def print_teardown_dry_run(teardown_steps: Iterable[TeardownStep]) -> None:
    for step in teardown_steps:
        print(f"\n=== teardown host: {step.host} ===")
        print("teardown commands:")
        if step.custom_cmds:
            for cmd in step.custom_cmds:
                print(f"  - {cmd}")
        else:
            print("  - <none>")
        print("remove containers:")
        if step.container_cmds:
            for cmd in step.container_cmds:
                print(f"  - {cmd}")
        else:
            print("  - <none>")
        print("remove images:")
        if step.image_cmds:
            for cmd in step.image_cmds:
                print(f"  - {cmd}")
        else:
            print("  - <none>")


def execute_teardown(teardown_steps: Iterable[TeardownStep], dry_run: bool) -> None:
    for step in teardown_steps:
        print(f"\n### Tearing down host: {step.host}")
        for cmd in step.custom_cmds:
            run_cmd(cmd, dry_run=dry_run)
        for cmd in step.container_cmds:
            run_cmd(cmd, dry_run=dry_run)
        for cmd in step.image_cmds:
            run_cmd(cmd, dry_run=dry_run)


def execute_steps(
    steps: Iterable[DeploymentStep],
    config: Dict[str, Any],
    project_root: Path,
    dry_run: bool,
) -> None:
    conf_map = collect_conf_placeholders(project_root / "distro" / "conf")
    for step in steps:
        print(f"\n### Running deployment: {step.name}")
        run_cmd(step.docker_run_cmd, dry_run=dry_run)

        storage_inst = None
        if step.name.startswith("storage["):
            idx = int(step.name[step.name.find("[") + 1 : step.name.find("]")])
            storage_inst = get_path_value(config, "global.nodes.storage.instances")[idx]

        rep_cmds = []
        if should_apply_placeholder_replacements(step.name):
            rep_cmds = build_replacement_commands(
                step.host, step.container_name, conf_map, config, project_root, storage_inst
            )
        for file_path, old, new, cmd in rep_cmds:
            print(f"replace {file_path}: {old} -> {new}")
            if new == "<UNRESOLVED>":
                continue
            run_cmd(cmd, dry_run=dry_run)

        for cmd in step.config_cmds:
            run_cmd(cmd, dry_run=dry_run)
        for cmd in step.start_cmds:
            run_cmd(cmd, dry_run=dry_run)


def main() -> None:
    args = parse_args()
    script_dir = Path(__file__).resolve().parent
    config_path = resolve_config_path(args.config, script_dir)
    project_root = script_dir.parent.resolve()
    cfg = load_config(config_path)

    steps = make_steps(cfg, project_root, args.only)
    if args.teardown:
        teardown_steps = make_teardown_steps(
            steps, cfg, project_root, remove_images=args.remove_images
        )
        if args.dry_run:
            print_teardown_dry_run(teardown_steps)
            return
        execute_teardown(teardown_steps, dry_run=False)
        return

    if args.init:
        init_steps = make_init_steps(steps, cfg, project_root)
        if args.dry_run:
            print_init_dry_run(init_steps)
            return
        execute_init(init_steps, dry_run=False)
        return

    if args.dry_run:
        print_dry_run(steps)
        return

    execute_steps(steps, cfg, project_root, dry_run=False)


if __name__ == "__main__":
    main()
