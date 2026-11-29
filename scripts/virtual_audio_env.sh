#!/usr/bin/env bash
# 仮想マイク/スピーカー(PulseAudioのnull sinkとそのmonitor)を用意し、ALSAの既定をPulseAudioへ向ける。
# 使い方: source scripts/virtual_audio_env.sh   (XDG_RUNTIME_DIRを現シェルへ設定するためsourceする)
# 試験: cargo test -p open-karaoke-core --features virtual-audio --test virtual_audio -- --ignored --test-threads=1
# 補足: 仮想デバイスにはハードウェアが無い。callback・queue・sample counterは実物だが、遅延と
#       capture/outputの時計の関係は仮想で、実機の遅延や精度の根拠にはならない。
set -u
fail() { echo "virtual audio: $1" >&2; return 1 2>/dev/null || exit 1; }
need_install=0
command -v pulseaudio >/dev/null 2>&1 || need_install=1
pkg-config --exists alsa 2>/dev/null || need_install=1
dpkg -s libasound2-plugins >/dev/null 2>&1 || need_install=1
if [ "$need_install" = 1 ]; then
  echo "必要なパッケージを導入します (apt: pulseaudio pulseaudio-utils libasound2-dev libasound2-plugins)"
  SUDO=""
  [ "$(id -u)" != 0 ] && SUDO="sudo"
  $SUDO apt-get update >/dev/null
  DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y pulseaudio pulseaudio-utils libasound2-dev libasound2-plugins >/dev/null \
    || fail "パッケージの導入に失敗しました"
fi
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/virtual-audio-xdg}"
mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
if ! pactl info >/dev/null 2>&1; then
  pulseaudio --daemonize=yes --exit-idle-time=-1 --disallow-exit -n \
    -L "module-native-protocol-unix" -L "module-always-sink" >/dev/null 2>&1
  for _ in 1 2 3 4 5 6 7 8 9 10; do pactl info >/dev/null 2>&1 && break; sleep 0.3; done
fi
pactl info >/dev/null 2>&1 || fail "pulseaudioを起動できませんでした (XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR)"
if ! pactl list short sinks | grep -q '^[0-9]*[[:space:]]vspeaker[[:space:]]'; then
  pactl load-module module-null-sink sink_name=vspeaker rate=48000 channels=2 \
    sink_properties=device.description=VirtualSpeaker >/dev/null || fail "null sinkを作れませんでした"
fi
pactl set-default-sink vspeaker || fail "既定sinkを設定できませんでした"
pactl set-default-source vspeaker.monitor || fail "既定sourceを設定できませんでした"   # 出した音がそのままマイクに戻る(loopback)
if [ ! -f "$HOME/.asoundrc" ]; then
  printf 'pcm.!default { type pulse }\nctl.!default { type pulse }\n' >"$HOME/.asoundrc"
fi
echo "virtual audio ready: sink=vspeaker source=vspeaker.monitor (XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR)"
