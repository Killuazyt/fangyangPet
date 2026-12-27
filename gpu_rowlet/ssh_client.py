from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import shlex
import shutil
import subprocess
from threading import Event, Timer
import time

from .config import AppConfig
from .credentials import get_password
from .gpu import ComputeProcess, GpuStatus, status_from_remote_output


REMOTE_GPU_SCRIPT = r"""
set -u
export LC_ALL=C
echo __GPU__
nvidia-smi --query-gpu=index,uuid,name,utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits || exit $?
echo __PROCS__
# Reuse the exact same process list for card assignment and metadata.
# Only a successful query reaches __PS__, even if it returned no rows.
if rows=$(nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits); then
  printf '%s\n' "$rows"
else
  rows=""
  incomplete=yes
fi
boot=$(awk '$1 == "btime" {print $2; exit}' /proc/stat 2>/dev/null)
IFS= read -r boot_id 2>/dev/null < /proc/sys/kernel/random/boot_id || boot_id=""
hz=$(getconf CLK_TCK 2>/dev/null)
now=$(date +%s)
read_start() {
  local pid="$1" stats fields ticks
  started="" state="" identity="" ppid="" exit_word=""
  # stat field 22 is the start tick since boot. Strip through the last ')'
  # first because the process name itself can contain ')' or spaces.
  if IFS= read -r stats 2>/dev/null < "/proc/$pid/stat"; then
    read -ra fields <<< "${stats##*) }"
    state="${fields[0]:-}"
    ppid="${fields[1]:-}"
    ticks="${fields[19]:-}"
    exit_word="${fields[49]:-}"
    if [[ -n "$boot_id" && $ticks =~ ^[0-9]+$ ]]; then
      identity="$boot_id:$ticks"
    fi
    if [[ $boot =~ ^[0-9]+$ && $hz =~ ^[1-9][0-9]*$ && $ticks =~ ^[0-9]+$ ]]; then
      started=$((boot + ticks / hz))
    fi
  fi
}
visible=no
if [[ -r /proc/self/stat ]] && awk '
  $2 == "/proc" && $3 == "proc" && $4 !~ /hidepid=/ {ok=1}
  END {exit !ok}
' /proc/mounts 2>/dev/null; then
  visible=yes
fi

# Optional, read-only, account-local foreground job records. Never source a
# file or interpolate its contents as commands. Bound both bytes and rows.
declare -A registered=()
read_runs() {
  local path snapshot="" scope=off tag pid token start end phase value label
  local identity state started ppid exit_word count=0
  echo __RUNS__
  if [[ ${rowlet_jobs:-0} == 1 && -n "${HOME:-}" && $boot_id =~ ^[a-f0-9-]{36}$ ]]; then
    path="$HOME/.cache/fangyang-pet/$boot_id.v1"
    scope=ok
    if [[ -e "$path" || -L "$path" ]]; then
      scope=unavailable
      if [[ -f "$path" && -O "$path" && ! -L "$path" && -r "$path" ]] &&
         snapshot=$(head -c 131073 2>/dev/null < "$path") && ((${#snapshot} < 131072)); then
        scope=ok
      fi
    fi
  fi
  printf 'scope|%s|%s\n' "$boot_id" "$scope"
  if [[ $scope != ok || -z "$snapshot" ]]; then return 0; fi
  while IFS='|' read -r tag pid token start end phase value label; do
    ((++count))
    if ((count > 256)) || [[ $tag != job || ! $pid =~ ^[1-9][0-9]{0,8}$ ||
          $token != "$boot_id:"* || ! ${token#*:} =~ ^[0-9]{1,20}$ ||
          ! $start =~ ^[0-9]{1,11}$ || ! $end =~ ^[0-9]{1,11}$ ||
          ! $phase =~ ^(running|exit|signal|spawn)$ || ! $value =~ ^[0-9]{1,4}$ ||
          -z "$label" || "$label" == *'|'* || ${#label} -gt 192 ]]; then
      echo invalid
      break
    fi
    if [[ $phase == running ]]; then
      read_start "$pid"
      if [[ -n "$identity" && "$identity" == "$token" && $state != Z && $state != X ]]; then
        registered[$pid]="$token"
      elif [[ -n "$identity" || ( $visible == yes && ! -d "/proc/$pid" ) ]]; then
        phase=missing
      fi
    fi
    printf 'job|%s|%s|%s|%s|%s|%s|%s\n' "$pid" "$token" "$start" "$end" "$phase" "$value" "$label"
  done <<< "$snapshot"
}
find_wrapper() {
  local ancestor="$1" level identity state started ppid exit_word
  task_key=""
  ((${#registered[@]})) || return 0
  for ((level=0; level<16; ++level)); do
    [[ $ancestor =~ ^[1-9][0-9]{0,8}$ && $ancestor != 1 ]] || break
    read_start "$ancestor"
    if [[ -n "$identity" && "${registered[$ancestor]:-}" == "$identity" ]]; then
      task_key="$ancestor@$identity"
      break
    fi
    ancestor="$ppid"
  done
}
read_runs
if [[ -z "${incomplete:-}" ]]; then echo __PS__; fi
declare -A sampled=()
while read -r pid; do
  sampled[$pid]=1
  elapsed="" comm="" args=""
  read_start "$pid"
  if [[ -n "$started" && $now =~ ^[0-9]+$ ]] && ((now >= started)); then
    elapsed=$((now - started))
  fi
  user=$(ps -o user:64= -p "$pid" 2>/dev/null)
  IFS= read -r comm 2>/dev/null < "/proc/$pid/comm" || comm=""
  if [[ -r "/proc/$pid/cmdline" ]]; then
    args=$(head -c 8192 2>/dev/null < "/proc/$pid/cmdline" | tr '\000-\037' ' ')
  fi
  find_wrapper "$ppid"
  printf 'v4|%s|%s|%s|%s|%s|%s|%s|%s\n' "$pid" "${user//|/ }" "$started" "$elapsed" "$identity" "$task_key" "${comm//|/ }" "$args"
done < <(awk -F, '$2 ~ /^[[:space:]]*[0-9]+[[:space:]]*$/ && !seen[$2]++ {print $2}' <<< "$rows")

# Check only previously seen training PIDs. On a restricted procfs mount,
# a hidden PID and an exited PID can look identical. Defer the notification.
check_previous() {
  local pid
  echo __CHECK__
  for pid in "$@"; do
    [[ -z "${sampled[$pid]:-}" ]] || continue
    read_start "$pid"
    if [[ $state == Z && -n "$identity" && $exit_word =~ ^[1-9][0-9]{0,4}$ ]]; then
      printf '%s|gone|%s|%s\n' "$pid" "$identity" "$exit_word"
    elif [[ $state == Z || $state == X || ( $visible == yes && ! -d "/proc/$pid" ) ]]; then
      printf '%s|gone\n' "$pid"
    elif [[ -n "$identity" ]]; then
      printf '%s|%s\n' "$pid" "$identity"
    fi
  done
}
"""


@dataclass(frozen=True)
class SshResult:
    returncode: int
    stdout: str
    stderr: str


class SshGpuClient:
    def __init__(self, config: AppConfig, owner: str | None = None) -> None:
        self.config = config
        self.owner = config.username if owner is None else owner
        self._watching: dict[int, ComputeProcess] = {}

    def poll(self) -> GpuStatus:
        if not self.config.is_connection_configured:
            raise RuntimeError("请先在监控中心配置服务器地址、端口和账号。")
        own = self.owner == self.config.username
        script = f"rowlet_jobs={int(own)}\n" + REMOTE_GPU_SCRIPT
        if self._watching:
            # Only decimal PIDs are interpolated, never usernames or commands.
            script += "check_previous " + " ".join(f"{pid:d}" for pid in self._watching)
        result = run_ssh_command(self.config, script)
        if result.returncode != 0:
            raise RuntimeError(_format_ssh_error(result))
        status = status_from_remote_output(
            result.stdout,
            idle_util_threshold=self.config.idle_util_threshold,
            idle_memory_threshold_mb=self.config.idle_memory_threshold_mb,
            watching=self._watching.values(),
        )
        if status.processes_complete:
            self._watching = {
                proc.pid: proc
                for proc in (*status.processes, *status.running_off_gpu)
                if proc.user == self.owner and proc.pid is not None
            }
        return status

    def test_connection(self, *, password: str | None = None) -> SshResult:
        command = "command -v nvidia-smi >/dev/null && nvidia-smi -L"
        return run_ssh_command(self.config, command, password=password)


def run_ssh_command(config: AppConfig, remote_command: str, *, password: str | None = None) -> SshResult:
    if not config.is_connection_configured:
        return SshResult(1, "", "服务器连接信息不完整。")
    return run_paramiko_command(config, remote_command, password=password)


def run_paramiko_command(
    config: AppConfig, remote_command: str, *, password: str | None = None, input_data: bytes | None = None
) -> SshResult:
    try:
        import paramiko
    except ImportError as exc:
        raise RuntimeError("缺少 Paramiko，请安装 requirements.txt 中的依赖。") from exc

    key_filename = None
    if config.auth_method == "key":
        password = None
        if not config.identity_file or not config.identity_file.is_file():
            raise FileNotFoundError("找不到 SSH 私钥，请检查服务器设置中的文件路径。")
        key_filename = str(config.identity_file)
    else:
        if password is None:
            password = get_password(config.credential_service, config.credential_key)
        if not password:
            raise RuntimeError("未找到已保存的密码，请编辑服务器并重新输入密码。")

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    try:
        client.connect(
            hostname=config.host,
            port=config.port,
            username=config.username,
            password=password,
            key_filename=key_filename,
            look_for_keys=False,
            allow_agent=False,
            timeout=config.ssh_connect_timeout_seconds,
            banner_timeout=config.ssh_connect_timeout_seconds,
            auth_timeout=config.ssh_connect_timeout_seconds,
        )
        return _exec_result(
            client,
            build_remote_shell_command(remote_command),
            config.ssh_connect_timeout_seconds + 30,
            input_data=input_data,
        )
    except paramiko.BadHostKeyException:
        return SshResult(1, "", "服务器主机密钥与 known_hosts 不符。请联系管理员核实指纹后再连接。")
    except paramiko.AuthenticationException:
        return SshResult(1, "", "SSH 身份验证失败，请检查用户名与密码或私钥。")
    except Exception as exc:
        if "not found in known_hosts" in str(exc):
            return SshResult(1, "", "尚未信任此主机。请先用 SSH 核对主机指纹并加入 known_hosts。")
        return SshResult(1, "", str(exc))
    finally:
        client.close()


def _exec_result(client, command: str, timeout: float, *, input_data: bytes | None = None) -> SshResult:
    """One deadline for SSH command acknowledgement, output, and exit status."""
    # Paramiko's channel timeout does not cover its internal exec-request
    # acknowledgement wait. Closing the client releases that wait as well.
    expired = Event()

    def abort() -> None:
        expired.set()
        client.close()

    deadline = time.monotonic() + timeout
    timer = Timer(timeout, abort)
    timer.name = "rowlet-ssh-deadline"
    timer.daemon = True
    timer.start()
    try:
        stdin, stdout, _ = client.exec_command(command, timeout=timeout)
        if input_data is not None:
            stdin.write(input_data)
            stdin.flush()
        stdin.close()
        result = _read_result(stdout.channel, deadline - time.monotonic())
    except Exception as exc:
        if expired.is_set():
            raise TimeoutError("远端 GPU 查询超时。") from exc
        raise
    finally:
        timer.cancel()
        timer.join()
    if expired.is_set():
        raise TimeoutError("远端 GPU 查询超时。")
    return result


def _read_result(channel, timeout: float) -> SshResult:
    """Drain both SSH streams before waiting for exit, including long command lines."""
    deadline = time.monotonic() + timeout
    stdout, stderr = bytearray(), bytearray()
    while time.monotonic() < deadline:
        if channel.recv_ready():
            stdout.extend(channel.recv(65536))
        if channel.recv_stderr_ready():
            stderr.extend(channel.recv_stderr(65536))
        if len(stdout) + len(stderr) > 16 * 1024 * 1024:
            raise RuntimeError("远端 GPU 信息超过 16 MiB，已停止读取。")
        finished = channel.exit_status_ready() and (channel.eof_received or channel.closed)
        if channel.recv_ready() or channel.recv_stderr_ready():
            continue
        if finished:
            return SshResult(
                channel.recv_exit_status(), stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace")
            )
        time.sleep(0.02)
    raise TimeoutError("远端 GPU 查询超时。")


def run_openssh_command(config: AppConfig, remote_command: str) -> SshResult:
    if not config.identity_file or not config.identity_file.exists():
        raise FileNotFoundError(f"SSH identity file not found: {config.identity_file}")

    ssh = shutil.which("ssh")
    if not ssh:
        raise FileNotFoundError("ssh.exe was not found in PATH.")

    command = build_ssh_command(config, remote_command, ssh_path=ssh)
    completed = subprocess.run(
        command,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=config.ssh_connect_timeout_seconds + 30,
        check=False,
    )
    return SshResult(completed.returncode, completed.stdout, completed.stderr)


def build_ssh_command(config: AppConfig, remote_command: str, ssh_path: str = "ssh") -> list[str]:
    if not config.identity_file:
        raise ValueError("identity_file is required for OpenSSH command mode.")
    destination = f"{config.username}@{config.host}"
    return [
        ssh_path,
        "-i",
        str(Path(config.identity_file)),
        "-p",
        str(config.port),
        "-o",
        "BatchMode=yes",
        "-o",
        "PasswordAuthentication=no",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"ConnectTimeout={config.ssh_connect_timeout_seconds}",
        "--",
        destination,
        build_remote_shell_command(remote_command),
    ]


def build_remote_shell_command(remote_command: str) -> str:
    return f"bash -lc {shlex.quote(remote_command)}"


def _format_ssh_error(result: SshResult) -> str:
    stderr = result.stderr.strip()
    # A partial stdout may contain other users' full commands.
    detail = stderr[:512] or "未收到有效的监控数据"
    return f"显卡查询失败（退出码 {result.returncode}）。{detail}"
