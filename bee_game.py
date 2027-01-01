"""經典小蜜蜂射擊遊戲 (Galaga-style Arcade Bee Shooter)

純 Python 標準庫實作（tkinter + winsound），無需安裝任何額外套件。
執行方式：
    python bee_game.py

操作方式：
    ← / → 或 A / D  ：左右移動戰機
    空白鍵 (Space)  ：發射雷射（按住可連發）
    Enter           ：開始遊戲 / 重新開始
    P               ：暫停 / 繼續
    M               ：靜音切換
    Esc             ：離開遊戲
"""

from __future__ import annotations

import io
import json
import math
import os
import random
import struct
import sys
import threading
import time
import tkinter as tk
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    import winsound  # type: ignore[attr-defined]
    HAS_WINSOUND = True
except ImportError:
    HAS_WINSOUND = False


# ---------------------------------------------------------------------------
# 常數設定
# ---------------------------------------------------------------------------
GAME_WIDTH = 620
GAME_HEIGHT = 760
HUD_TOP = 64
HUD_BOTTOM = 44
PLAY_LEFT = 24
PLAY_RIGHT = GAME_WIDTH - 24
PLAYER_Y = GAME_HEIGHT - HUD_BOTTOM - 40

BG_COLOR = "#060814"
COLOR_TEXT = "#f5f7ff"
COLOR_GOLD = "#ffd84d"
COLOR_CYAN = "#5ce1e6"
COLOR_RED = "#ff4d6d"
COLOR_GREEN = "#5ef2a5"
COLOR_MUTED = "#7b84a8"

HIGHSCORE_FILE = Path(__file__).resolve().parent / "bee_highscore.json"

# 遊戲狀態
STATE_TITLE = "title"
STATE_PLAYING = "playing"
STATE_STAGE_CLEAR = "stage_clear"
STATE_GAME_OVER = "game_over"


# ---------------------------------------------------------------------------
# 復古 8-bit 音效合成（純標準庫，Windows 透過 winsound 背景執行緒播放）
# ---------------------------------------------------------------------------
class SoundEngine:
    """使用程式動態合成的記憶體 WAV（搭配 winsound 背景執行緒）。

    Windows 的 winsound.PlaySound 不支援 SND_MEMORY | SND_ASYNC，
    因此改在獨立的 daemon 執行緒中以 SND_MEMORY 同步播放，
    既不阻塞遊戲主迴圈，也不需要在磁碟產生額外音效檔。
    """

    PRIORITY: Dict[str, int] = {
        "dive": 1,
        "shoot": 1,
        "hit_armor": 2,
        "enemy_die": 3,
        "boss_die": 4,
        "powerup": 4,
        "player_hit": 5,
        "stage_clear": 5,
        "bomb": 6,
        "game_over": 6,
    }

    BEEP_FALLBACK: Dict[str, List[Tuple[int, int]]] = {
        "shoot": [(920, 55)],
        "hit_armor": [(660, 45), (520, 45)],
        "enemy_die": [(340, 65), (200, 65)],
        "boss_die": [(440, 70), (260, 90), (140, 110)],
        "player_hit": [(220, 120), (130, 180)],
        "powerup": [(523, 60), (659, 60), (784, 90)],
        "stage_clear": [(523, 75), (659, 75), (784, 75), (1046, 150)],
        "dive": [(620, 80)],
        "bomb": [(180, 140), (110, 180), (70, 220)],
        "game_over": [(392, 130), (330, 130), (262, 150), (196, 260)],
    }

    def __init__(self) -> None:
        self.enabled = HAS_WINSOUND
        self.muted = False
        self._clips: Dict[str, bytes] = {}
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._pending: Optional[Tuple[int, float, str]] = None
        self._stopping = False
        self._worker: Optional[threading.Thread] = None

        if self.enabled:
            self._build_clips()
            self._worker = threading.Thread(
                target=self._run_worker, name="BeeSoundWorker", daemon=True
            )
            self._worker.start()

    def _tone_bytes(
        self,
        segments: List[Tuple[float, float, float, str]],
        sample_rate: int = 22050,
        volume: float = 0.34,
    ) -> bytes:
        """將多段 (start_freq, end_freq, duration_sec, wave_type) 合成為 WAV bytes。"""
        samples: List[int] = []
        phase = 0.0
        for f0, f1, dur, kind in segments:
            n = max(1, int(sample_rate * dur))
            for i in range(n):
                t = i / n
                freq = f0 + (f1 - f0) * t
                # 微微淡入淡出避免爆音
                attack = min(1.0, i / max(1, int(sample_rate * 0.004)))
                env = attack * (1.0 - t * 0.80)
                if kind == "square":
                    val = 1.0 if math.sin(phase) >= 0 else -1.0
                elif kind == "noise":
                    val = random.uniform(-1.0, 1.0)
                elif kind == "tri":
                    s = (phase / (2.0 * math.pi)) % 1.0
                    val = 4.0 * s - 1.0 if s < 0.5 else 3.0 - 4.0 * s
                else:
                    val = math.sin(phase)
                phase += 2.0 * math.pi * freq / sample_rate
                amp = max(-1.0, min(1.0, val * env * volume))
                samples.append(int(amp * 32767))

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        return buf.getvalue()

    def _build_clips(self) -> None:
        self._clips["shoot"] = self._tone_bytes(
            [(1040, 300, 0.07, "square")], volume=0.26
        )
        self._clips["hit_armor"] = self._tone_bytes(
            [(640, 920, 0.055, "square"), (460, 260, 0.055, "tri")], volume=0.30
        )
        self._clips["enemy_die"] = self._tone_bytes(
            [(380, 120, 0.07, "square"), (190, 55, 0.10, "noise")], volume=0.34
        )
        self._clips["boss_die"] = self._tone_bytes(
            [(520, 220, 0.07, "square"), (240, 60, 0.16, "noise"), (120, 40, 0.12, "square")],
            volume=0.38,
        )
        self._clips["player_hit"] = self._tone_bytes(
            [(260, 70, 0.14, "noise"), (190, 48, 0.24, "square")], volume=0.40
        )
        self._clips["powerup"] = self._tone_bytes(
            [(523, 659, 0.065, "square"), (659, 784, 0.065, "square"), (784, 1046, 0.11, "square")],
            volume=0.32,
        )
        self._clips["stage_clear"] = self._tone_bytes(
            [
                (523, 523, 0.085, "square"),
                (659, 659, 0.085, "square"),
                (784, 784, 0.085, "square"),
                (1046, 1046, 0.20, "tri"),
            ],
            volume=0.34,
        )
        self._clips["dive"] = self._tone_bytes(
            [(680, 340, 0.11, "tri")], volume=0.22
        )
        self._clips["bomb"] = self._tone_bytes(
            [(220, 60, 0.18, "noise"), (160, 45, 0.28, "noise"), (110, 38, 0.22, "square")],
            volume=0.42,
        )
        self._clips["game_over"] = self._tone_bytes(
            [
                (260, 75, 0.14, "noise"),
                (392, 370, 0.14, "square"),
                (330, 310, 0.14, "square"),
                (262, 240, 0.16, "square"),
                (196, 130, 0.34, "tri"),
            ],
            volume=0.40,
        )

    def _run_worker(self) -> None:
        while True:
            self._event.wait()
            with self._lock:
                if self._stopping:
                    return
                item = self._pending
                self._pending = None
                self._event.clear()

            if item is None or self.muted:
                continue

            _prio, queued_at, name = item
            # 丟棄等待過久的音效，避免連射時產生延遲堆積
            if time.perf_counter() - queued_at > 0.35:
                continue

            data = self._clips.get(name)
            if data is None:
                continue

            try:
                winsound.PlaySound(
                    data,
                    winsound.SND_MEMORY | winsound.SND_NODEFAULT,
                )
            except RuntimeError:
                # 若音訊裝置拒播記憶體 WAV，改用內建 Beep 備援
                for freq, dur_ms in self.BEEP_FALLBACK.get(name, []):
                    if self.muted or self._stopping:
                        break
                    try:
                        winsound.Beep(freq, dur_ms)
                    except RuntimeError:
                        break

    def play(self, name: str) -> None:
        if not self.enabled or self.muted or name not in self._clips:
            return
        prio = self.PRIORITY.get(name, 1)
        now = time.perf_counter()
        with self._lock:
            if self._pending is not None:
                cur_prio, cur_at, _cur_name = self._pending
                # 不讓低優先級音效覆蓋尚未播出的重要音效（如擊殺、受傷、遊戲結束）
                if prio < cur_prio and (now - cur_at) < 0.25:
                    return
            self._pending = (prio, now, name)
            self._event.set()

    def toggle_mute(self) -> bool:
        self.muted = not self.muted
        if self.muted:
            with self._lock:
                self._pending = None
                self._event.clear()
        return self.muted

    def close(self) -> None:
        with self._lock:
            self._stopping = True
            self._pending = None
            self._event.set()


# ---------------------------------------------------------------------------
# 像素精靈圖產生器
# ---------------------------------------------------------------------------
def build_sprite(
    root: tk.Misc,
    rows: List[str],
    palette: Dict[str, str],
    scale: int = 3,
) -> tk.PhotoImage:
    h = len(rows)
    w = max(len(r) for r in rows)
    img = tk.PhotoImage(master=root, width=w * scale, height=h * scale)
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            color = palette.get(ch)
            x0, y0 = x * scale, y * scale
            if color is None:
                for dy in range(scale):
                    for dx in range(scale):
                        img.transparency_set(x0 + dx, y0 + dy, True)
            else:
                img.put(color, to=(x0, y0, x0 + scale, y0 + scale))
    return img


def create_sprites(root: tk.Misc) -> Dict[str, tk.PhotoImage]:
    sprites: Dict[str, tk.PhotoImage] = {}

    # 玩家經典戰機 (13x13)
    player_rows = [
        "......W......",
        "......W......",
        ".....WWW.....",
        ".....WCW.....",
        "..R..WCW..R..",
        "..R..WWW..R..",
        ".BWW.WRW.WWB.",
        ".BWWBWRWBWWB.",
        "BWWBBWRWBBWWB",
        "BWWRBWWWBWRWB",
        "B..R.W.W.R..B",
        ".....F.F.....",
        "......Y......",
    ]
    player_palette = {
        "W": "#eef4ff",
        "B": "#3898ff",
        "R": "#ff3b5c",
        "C": "#6cf0ff",
        "F": "#ff9e2c",
        "Y": "#ffe866",
    }
    player_rows_alt = list(player_rows)
    player_rows_alt[11] = ".....Y.Y....."
    player_rows_alt[12] = ".....F.F....."

    sprites["player_0"] = build_sprite(root, player_rows, player_palette, scale=3)
    sprites["player_1"] = build_sprite(root, player_rows_alt, player_palette, scale=3)
    sprites["life_icon"] = build_sprite(root, player_rows[:11], player_palette, scale=2)

    # 若同目錄有客製戰機去背圖檔，優先載入（純 tkinter PhotoImage 支援 PNG）
    base_dir = Path(__file__).resolve().parent
    custom_map = {
        "player_0": base_dir / "player_ship_0.png",
        "player_1": base_dir / "player_ship_1.png",
        "life_icon": base_dir / "player_life.png",
    }
    for key, path in custom_map.items():
        if path.exists():
            try:
                sprites[key] = tk.PhotoImage(master=root, file=str(path))
            except tk.TclError:
                pass

    # 黃藍小蜜蜂 Drone (11x10)
    drone_0 = [
        "..A.....A..",
        "...A...A...",
        ".WW.YYY.WW.",
        "WWWWYRYYWWW",
        "WW.YBKYB.WW",
        "...YYYYY...",
        "..B.YKY.B..",
        ".B..YYY..B.",
        "....Y.Y....",
        ".....Y.....",
    ]
    drone_1 = [
        "..A.....A..",
        "...A...A...",
        "...YYYYY...",
        "..WWYRYYWW.",
        ".WWYBKYBWW.",
        ".WWYYYYYWW.",
        "..B.YKY.B..",
        ".B..YYY..B.",
        "....Y.Y....",
        ".....Y.....",
    ]
    drone_pal = {
        "A": "#7ce8ff",
        "W": "#d9f4ff",
        "Y": "#ffd43b",
        "B": "#2f80ed",
        "K": "#1a1f36",
        "R": "#ff4d6d",
    }
    sprites["drone_0"] = build_sprite(root, drone_0, drone_pal, scale=3)
    sprites["drone_1"] = build_sprite(root, drone_1, drone_pal, scale=3)

    # 紅蝶蜂 Red Wasp (11x10)
    wasp_0 = [
        "...R...R...",
        ".RR.OOO.RR.",
        "RRROYWYORRR",
        "RRROKWKORRR",
        ".RR.OOO.RR.",
        "..R.KRK.R..",
        "...RROOR...",
        "..R..O..R..",
        ".R...O...R.",
        ".....R.....",
    ]
    wasp_1 = [
        "...R...R...",
        "..R.OOO.R..",
        "..ROYWYOR..",
        ".RROKWKORR.",
        "RRROOOORRRR",
        "RR..KRK..RR",
        "...RROOR...",
        "..R..O..R..",
        ".....O.....",
        ".....R.....",
    ]
    wasp_pal = {
        "R": "#ff3b6b",
        "O": "#ff9e2c",
        "Y": "#ffe866",
        "W": "#ffffff",
        "K": "#24132a",
    }
    sprites["wasp_0"] = build_sprite(root, wasp_0, wasp_pal, scale=3)
    sprites["wasp_1"] = build_sprite(root, wasp_1, wasp_pal, scale=3)

    # 蜂王 Boss Bee (13x11)
    boss_0 = [
        "..Y..G.G..Y..",
        "...GGGGGGG...",
        ".TTGGYGYGGTT.",
        "TTTGGKGKGGTTT",
        "TT.GGRGRGG.TT",
        ".T.GGGGGGG.T.",
        "...GYGGGYG...",
        "..GG.YYY.GG..",
        "..G..G.G..G..",
        ".Y...Y.Y...Y.",
        "......Y......",
    ]
    boss_1 = [
        "..Y..G.G..Y..",
        "...GGGGGGG...",
        "..TGGYGYGGTT.",
        "..TGGKGKGGTT.",
        ".TTGGRGRGGTTT",
        "TTTGGGGGGGTTT",
        ".T.GYGGGYG.T.",
        "..GG.YYY.GG..",
        "..G..G.G..G..",
        ".Y...Y.Y...Y.",
        "......Y......",
    ]
    boss_pal_full = {
        "G": "#2ce69b",
        "T": "#25b8ff",
        "Y": "#ffe047",
        "R": "#ff3b5c",
        "K": "#14242b",
    }
    boss_pal_dmg = {
        "G": "#b44dff",
        "T": "#ff4d94",
        "Y": "#ffd43b",
        "R": "#ffffff",
        "K": "#26102d",
    }
    sprites["boss_full_0"] = build_sprite(root, boss_0, boss_pal_full, scale=3)
    sprites["boss_full_1"] = build_sprite(root, boss_1, boss_pal_full, scale=3)
    sprites["boss_dmg_0"] = build_sprite(root, boss_0, boss_pal_dmg, scale=3)
    sprites["boss_dmg_1"] = build_sprite(root, boss_1, boss_pal_dmg, scale=3)

    # 若同目錄有老鷹敵人圖檔（由 eagle.jpg 產生），優先載入
    base_dir = Path(__file__).resolve().parent
    eagle_keys = [
        "drone_0",
        "drone_1",
        "wasp_0",
        "wasp_1",
        "boss_full_0",
        "boss_full_1",
        "boss_dmg_0",
        "boss_dmg_1",
    ]
    for key in eagle_keys:
        path = base_dir / f"eagle_{key}.png"
        if path.exists():
            try:
                sprites[key] = tk.PhotoImage(master=root, file=str(path))
            except tk.TclError:
                pass
        sh_path = base_dir / f"eagle_shadow_{key}.png"
        if sh_path.exists():
            try:
                sprites[f"shadow_{key}"] = tk.PhotoImage(master=root, file=str(sh_path))
            except tk.TclError:
                pass

    # 雷電風格捲動城市背景與主角投影
    bg_path = base_dir / "raiden_bg.png"
    if bg_path.exists():
        try:
            sprites["raiden_bg"] = tk.PhotoImage(master=root, file=str(bg_path))
        except tk.TclError:
            pass
    psh_path = base_dir / "player_shadow.png"
    if psh_path.exists():
        try:
            sprites["player_shadow"] = tk.PhotoImage(master=root, file=str(psh_path))
        except tk.TclError:
            pass

    return sprites


# ---------------------------------------------------------------------------
# 資料結構
# ---------------------------------------------------------------------------
@dataclass
class Star:
    x: float
    y: float
    speed: float
    size: int
    color: str
    twinkle_phase: float


@dataclass
class Bullet:
    x: float
    y: float
    vx: float
    vy: float
    from_player: bool
    kind: str = "laser"  # laser | stinger


@dataclass
class Particle:
    x: float
    y: float
    vx: float
    vy: float
    life: float
    max_life: float
    size: float
    color: str


@dataclass
class FloatingText:
    x: float
    y: float
    text: str
    color: str
    life: float
    max_life: float


@dataclass
class ShockwaveRing:
    x: float
    y: float
    radius: float
    max_radius: float
    life: float
    max_life: float
    color: str
    width: float = 3.0
    fill_fire: bool = False


@dataclass
class PowerUp:
    x: float
    y: float
    vy: float
    kind: str  # "double" | "shield" | "life"
    age: float = 0.0


@dataclass
class Bee:
    kind: str  # "boss" | "wasp" | "drone"
    row: int
    col: int
    hp: int
    max_hp: int
    points_form: int
    points_dive: int
    x: float
    y: float
    state: str = "entering"  # entering | formation | telegraph | diving | returning
    state_t: float = 0.0
    duration: float = 1.0
    p0: Tuple[float, float] = (0.0, 0.0)
    p1: Tuple[float, float] = (0.0, 0.0)
    p2: Tuple[float, float] = (0.0, 0.0)
    p3: Tuple[float, float] = (0.0, 0.0)
    shots_left: int = 0
    next_shot_t: float = 0.0
    hit_flash: float = 0.0
    enter_delay: float = 0.0


def cubic_bezier(
    t: float,
    p0: Tuple[float, float],
    p1: Tuple[float, float],
    p2: Tuple[float, float],
    p3: Tuple[float, float],
) -> Tuple[float, float]:
    u = 1.0 - t
    tt = t * t
    uu = u * u
    uuu = uu * u
    ttt = tt * t
    x = uuu * p0[0] + 3 * uu * t * p1[0] + 3 * u * tt * p2[0] + ttt * p3[0]
    y = uuu * p0[1] + 3 * uu * t * p1[1] + 3 * u * tt * p2[1] + ttt * p3[1]
    return x, y


# ---------------------------------------------------------------------------
# 主遊戲類別
# ---------------------------------------------------------------------------
class BeeGame:
    def __init__(self) -> None:
        self._enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.title("小蜜蜂 Bee Defender")
        self.root.configure(bg=BG_COLOR)
        self.root.resizable(False, False)

        self.canvas = tk.Canvas(
            self.root,
            width=GAME_WIDTH,
            height=GAME_HEIGHT,
            bg=BG_COLOR,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack()

        # 視窗置中
        self.root.update_idletasks()
        sx = (self.root.winfo_screenwidth() - GAME_WIDTH) // 2
        sy = max(10, (self.root.winfo_screenheight() - GAME_HEIGHT) // 2 - 20)
        self.root.geometry(f"{GAME_WIDTH}x{GAME_HEIGHT}+{sx}+{sy}")

        self.sound = SoundEngine()
        self.sprites = create_sprites(self.root)
        self.high_score = self._load_high_score()

        # 輸入狀態
        self.keys: set[str] = set()
        self.paused = False
        self.running = True

        # 遊戲資料
        self.state = STATE_TITLE
        self.score = 0
        self.stage = 1
        self.lives = 3
        self.bombs = 3
        self.player_x = GAME_WIDTH / 2.0
        self.player_y = float(PLAYER_Y)
        self.invuln_timer = 0.0
        self.shoot_cooldown = 0.0
        self.double_timer = 0.0
        self.has_shield = False
        self.shake_timer = 0.0
        self.shake_amp = 0.0
        self.stage_clear_timer = 0.0
        self.wave_time = 0.0
        self.global_time = 0.0
        self.dive_cooldown = 2.2
        self.combo_count = 0
        self.combo_timer = 0.0
        self.shots_fired = 0
        self.shots_hit = 0
        self.stage_bonus = 0
        self.bg_scroll = 0.0
        self.bomb_flash = 0.0
        self.homing_target: Optional[Tuple[float, float]] = None
        self.homing_tick = 0.0

        self.stars: List[Star] = self._create_stars()
        self.bees: List[Bee] = []
        self.bullets: List[Bullet] = []
        self.particles: List[Particle] = []
        self.rings: List[ShockwaveRing] = []
        self.floating_texts: List[FloatingText] = []
        self.powerups: List[PowerUp] = []

        # 標題畫面展示用的蜂群
        self._spawn_title_showcase()

        # 綁定事件
        self.root.bind("<KeyPress>", self._on_key_press)
        self.root.bind("<KeyRelease>", self._on_key_release)
        self.root.bind("<FocusOut>", self._on_focus_out)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._last_frame = time.perf_counter()
        self._loop()

    @staticmethod
    def _enable_dpi_awareness() -> None:
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 最高分讀寫
    # ------------------------------------------------------------------
    def _load_high_score(self) -> int:
        try:
            if HIGHSCORE_FILE.exists():
                data = json.loads(HIGHSCORE_FILE.read_text(encoding="utf-8"))
                return max(0, int(data.get("high_score", 0)))
        except Exception:
            pass
        return 0

    def _save_high_score(self) -> None:
        try:
            HIGHSCORE_FILE.write_text(
                json.dumps({"high_score": self.high_score}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _add_score(self, points: int) -> None:
        self.score += points
        if self.score > self.high_score:
            self.high_score = self.score

    # ------------------------------------------------------------------
    # 星空背景與展示蜂群
    # ------------------------------------------------------------------
    def _create_stars(self) -> List[Star]:
        palette = ["#eef4ff", "#a9c8ff", "#ffd875", "#ff9ec4", "#8ff5ff"]
        stars: List[Star] = []
        for _ in range(90):
            layer = random.choices([1, 2, 3], weights=[50, 32, 18])[0]
            stars.append(
                Star(
                    x=random.uniform(0, GAME_WIDTH),
                    y=random.uniform(0, GAME_HEIGHT),
                    speed={1: 24.0, 2: 52.0, 3: 92.0}[layer],
                    size={1: 1, 2: 2, 3: 2}[layer],
                    color=random.choice(palette),
                    twinkle_phase=random.uniform(0, math.tau),
                )
            )
        return stars

    def _spawn_title_showcase(self) -> None:
        self.bees.clear()
        self.bullets.clear()
        self.powerups.clear()
        self.particles.clear()
        self.floating_texts.clear()
        for row, kind in [(0, "boss"), (1, "wasp"), (2, "drone")]:
            cols = 4 if kind == "boss" else 6
            for col in range(cols):
                fx, fy = self._slot_position(row, col, total_cols=cols, base_y=185)
                self.bees.append(
                    Bee(
                        kind=kind,
                        row=row,
                        col=col,
                        hp=1,
                        max_hp=1,
                        points_form=100,
                        points_dive=200,
                        x=fx,
                        y=fy,
                        state="formation",
                    )
                )

    # ------------------------------------------------------------------
    # 關卡生成與隊形座標
    # ------------------------------------------------------------------
    def _slot_position(
        self, row: int, col: int, total_cols: Optional[int] = None, base_y: float = 126.0
    ) -> Tuple[float, float]:
        if total_cols is None:
            total_cols = 4 if row == 0 else 8
        spacing_x = 76.0 if total_cols == 4 else 58.0
        spacing_y = 50.0
        sway_x = math.sin(self.wave_time * 1.15) * 34.0
        breath = 1.0 + math.sin(self.wave_time * 2.1) * 0.055
        cx = GAME_WIDTH / 2.0 + sway_x
        offset_x = (col - (total_cols - 1) / 2.0) * spacing_x * breath
        offset_y = row * spacing_y * (1.0 + math.sin(self.wave_time * 2.1) * 0.035)
        return cx + offset_x, base_y + offset_y

    def _spawn_wave(self) -> None:
        self.bees.clear()
        self.bullets.clear()
        self.powerups.clear()
        self.wave_time = 0.0
        self.dive_cooldown = max(1.0, 2.2 - self.stage * 0.14)
        self.shots_fired = 0
        self.shots_hit = 0

        layout = [
            (0, 4, "boss", 2, 400, 800),
            (1, 8, "wasp", 1, 160, 320),
            (2, 8, "wasp", 1, 160, 320),
            (3, 8, "drone", 1, 100, 200),
            (4, 8, "drone", 1, 100, 200),
        ]

        for row, cols, kind, hp, p_form, p_dive in layout:
            for col in range(cols):
                side = -1 if col < cols // 2 else 1
                start_x = GAME_WIDTH / 2.0 + side * (GAME_WIDTH * 0.58)
                start_y = -40.0 - row * 18.0
                target_x, target_y = self._slot_position(row, col)
                p1 = (GAME_WIDTH / 2.0 + side * 260, 140 + row * 38)
                p2 = (GAME_WIDTH / 2.0 - side * 140, 320 - row * 20)
                delay = row * 0.16 + abs(col - (cols - 1) / 2.0) * 0.09
                self.bees.append(
                    Bee(
                        kind=kind,
                        row=row,
                        col=col,
                        hp=hp,
                        max_hp=hp,
                        points_form=p_form,
                        points_dive=p_dive,
                        x=start_x,
                        y=start_y,
                        state="entering",
                        state_t=0.0,
                        duration=0.95 + row * 0.06,
                        p0=(start_x, start_y),
                        p1=p1,
                        p2=p2,
                        p3=(target_x, target_y),
                        enter_delay=delay,
                    )
                )

    def _start_new_game(self) -> None:
        self.state = STATE_PLAYING
        self.paused = False
        self.score = 0
        self.stage = 1
        self.lives = 3
        self.bombs = 3
        self.player_x = GAME_WIDTH / 2.0
        self.player_y = float(PLAYER_Y)
        self.invuln_timer = 1.2
        self.double_timer = 0.0
        self.has_shield = False
        self.shoot_cooldown = 0.0
        self.combo_count = 0
        self.combo_timer = 0.0
        self.bomb_flash = 0.0
        self.homing_target = None
        self.particles.clear()
        self.rings.clear()
        self.floating_texts.clear()
        self._spawn_wave()
        self.sound.play("powerup")

    # ------------------------------------------------------------------
    # 輸入事件
    # ------------------------------------------------------------------
    def _on_key_press(self, event: tk.Event) -> None:
        key = event.keysym.lower()
        self.keys.add(key)

        if key == "escape":
            self._on_close()
            return
        if key == "m":
            muted = self.sound.toggle_mute()
            self._spawn_text(
                GAME_WIDTH / 2.0,
                HUD_TOP + 34,
                "靜音已開啟" if muted else "音效已開啟",
                COLOR_CYAN,
            )
            return
        if key == "p" and self.state == STATE_PLAYING:
            self.paused = not self.paused
            return
        if key in ("b", "x") and self.state == STATE_PLAYING and not self.paused:
            self._trigger_bomb()
            return
        if key in ("return", "space"):
            if self.state == STATE_TITLE:
                self._start_new_game()
                return
            if self.state == STATE_GAME_OVER and key == "return":
                self._start_new_game()
                return
        if key == "r" and self.state in (STATE_PLAYING, STATE_GAME_OVER):
            self._start_new_game()
            return

    def _on_key_release(self, event: tk.Event) -> None:
        self.keys.discard(event.keysym.lower())

    def _on_focus_out(self, _event: tk.Event) -> None:
        self.keys.clear()

    def _on_close(self) -> None:
        self.running = False
        self.sound.close()
        self._save_high_score()
        self.root.destroy()

    # ------------------------------------------------------------------
    # 特效與輔助函式
    # ------------------------------------------------------------------
    def _spawn_explosion(self, x: float, y: float, colors: List[str], count: int = 16, speed: float = 170.0) -> None:
        for _ in range(count):
            ang = random.uniform(0, math.tau)
            spd = random.uniform(speed * 0.25, speed)
            life = random.uniform(0.26, 0.58)
            self.particles.append(
                Particle(
                    x=x,
                    y=y,
                    vx=math.cos(ang) * spd,
                    vy=math.sin(ang) * spd,
                    life=life,
                    max_life=life,
                    size=random.uniform(2.5, 5.5),
                    color=random.choice(colors),
                )
            )

    def _spawn_text(self, x: float, y: float, text: str, color: str, life: float = 0.85) -> None:
        self.floating_texts.append(
            FloatingText(x=x, y=y, text=text, color=color, life=life, max_life=life)
        )

    def _spawn_ring(
        self,
        x: float,
        y: float,
        max_radius: float,
        color: str = "#ff6a26",
        life: float = 0.34,
        width: float = 3.0,
        fill_fire: bool = False,
    ) -> None:
        self.rings.append(
            ShockwaveRing(
                x=x,
                y=y,
                radius=6.0,
                max_radius=max_radius,
                life=life,
                max_life=life,
                color=color,
                width=width,
                fill_fire=fill_fire,
            )
        )

    def _trigger_bomb(self) -> None:
        if self.bombs <= 0:
            return
        self.bombs -= 1
        self.bomb_flash = 0.38
        self.invuln_timer = max(self.invuln_timer, 1.8)
        self._trigger_shake(12.0, 0.50)
        self.sound.play("bomb")

        # 清除畫面上所有敵彈
        cleared_bullets = sum(1 for b in self.bullets if not b.from_player)
        self.bullets = [b for b in self.bullets if b.from_player]
        if cleared_bullets > 0:
            self._add_score(cleared_bullets * 10)

        # 大範圍橘紅雷電衝擊波與火球
        self._spawn_ring(self.player_x, self.player_y - 20, 380, "#ffaa33", 0.58, width=6.0, fill_fire=True)
        self._spawn_ring(self.player_x, self.player_y - 20, 290, "#ff4d2e", 0.45, width=4.0)
        self._spawn_ring(self.player_x, self.player_y - 20, 200, "#ff68ff", 0.35, width=3.5)
        self._spawn_explosion(
            self.player_x, self.player_y - 30, ["#ffffff", COLOR_GOLD, "#ff8c2b", "#ff3b2f"], count=38, speed=320
        )
        self._spawn_text(GAME_WIDTH / 2, self.player_y - 52, "雷電轟炸 BOOM!", COLOR_GOLD, life=1.0)

        # 對所有在場敵人造成 2 點傷害
        survivors: List[Bee] = []
        for bee in self.bees:
            bee.hp -= 2
            if bee.hp <= 0:
                pts = bee.points_dive if bee.state in ("diving", "telegraph", "returning") else bee.points_form
                self._add_score(pts)
                self._spawn_ring(bee.x, bee.y, 48, "#ff6b2e", 0.32, width=3.0, fill_fire=True)
                self._spawn_explosion(bee.x, bee.y, ["#ffffff", COLOR_GOLD, "#ff6b2e"], count=14, speed=185)
                self._maybe_drop_powerup(bee)
            else:
                bee.hit_flash = 0.2
                survivors.append(bee)
        self.bees = survivors

    def _trigger_shake(self, amp: float = 6.0, duration: float = 0.22) -> None:
        self.shake_amp = max(self.shake_amp, amp)
        self.shake_timer = max(self.shake_timer, duration)

    def _fire_player_weapon(self) -> None:
        player_bullets = sum(1 for b in self.bullets if b.from_player)
        max_bullets = 14 if self.double_timer > 0 else 8
        if player_bullets >= max_bullets:
            return

        if self.double_timer > 0:
            # 雷電強化散射：雙發青紫電漿 + 兩翼斜飛雷電彈
            self.bullets.append(Bullet(self.player_x - 12, self.player_y - 26, 0, -720, True, "plasma"))
            self.bullets.append(Bullet(self.player_x + 12, self.player_y - 26, 0, -720, True, "plasma"))
            self.bullets.append(Bullet(self.player_x - 24, self.player_y - 16, -125, -670, True, "plasma"))
            self.bullets.append(Bullet(self.player_x + 24, self.player_y - 16, 125, -670, True, "plasma"))
            self.shots_fired += 4
            self.shoot_cooldown = 0.14
        else:
            # 基礎雷電雙管青紫電漿彈
            self.bullets.append(Bullet(self.player_x - 10, self.player_y - 26, 0, -710, True, "plasma"))
            self.bullets.append(Bullet(self.player_x + 10, self.player_y - 26, 0, -710, True, "plasma"))
            self.shots_fired += 2
            self.shoot_cooldown = 0.15
        self.sound.play("shoot")

    def _enemy_fire(self, bee: Bee, aimed: bool = True) -> None:
        speed = 255.0 + min(190.0, self.stage * 22.0)
        if aimed:
            dx = self.player_x - bee.x
            dy = max(80.0, self.player_y - bee.y)
            dist = math.hypot(dx, dy)
            vx = (dx / dist) * speed * 0.65
            vy = (dy / dist) * speed
            # 限制過斜的子彈
            max_vx = speed * 0.55
            vx = max(-max_vx, min(max_vx, vx))
        else:
            vx = 0.0
            vy = speed
        self.bullets.append(Bullet(bee.x, bee.y + 14, vx, vy, False, "stinger"))

    def _launch_dive(self) -> None:
        candidates = [b for b in self.bees if b.state == "formation"]
        if not candidates:
            return
        active_divers = sum(1 for b in self.bees if b.state in ("telegraph", "diving", "returning"))
        max_divers = min(5, 2 + self.stage // 2)
        if active_divers >= max_divers:
            return

        # 優先讓蜂王與紅蝶蜂俯衝
        weights = [3 if b.kind == "boss" else (2 if b.kind == "wasp" else 1) for b in candidates]
        count = 1
        if len(candidates) >= 2 and self.stage >= 2 and random.random() < 0.35:
            count = 2
        chosen: List[Bee] = []
        pool = list(zip(candidates, weights))
        for _ in range(min(count, len(pool))):
            total = sum(w for _, w in pool)
            r = random.uniform(0, total)
            acc = 0.0
            for idx, (bee, w) in enumerate(pool):
                acc += w
                if r <= acc:
                    chosen.append(bee)
                    pool.pop(idx)
                    break

        for bee in chosen:
            bee.state = "telegraph"
            bee.state_t = 0.0
            bee.duration = max(0.28, 0.45 - self.stage * 0.02)
        self.sound.play("dive")

    def _begin_bee_dive_path(self, bee: Bee) -> None:
        bee.state = "diving"
        bee.state_t = 0.0
        bee.duration = max(1.35, 2.35 - self.stage * 0.11)
        side = -1 if bee.x > GAME_WIDTH / 2.0 else 1
        if random.random() < 0.35:
            side = -side
        p0 = (bee.x, bee.y)
        p1 = (
            max(PLAY_LEFT + 10, min(PLAY_RIGHT - 10, bee.x + side * random.uniform(110, 210))),
            bee.y + random.uniform(70, 150),
        )
        p2 = (
            max(PLAY_LEFT + 20, min(PLAY_RIGHT - 20, self.player_x - side * random.uniform(40, 130))),
            max(220.0, self.player_y - random.uniform(90, 200)),
        )
        p3 = (
            max(PLAY_LEFT + 20, min(PLAY_RIGHT - 20, self.player_x + random.uniform(-130, 130))),
            GAME_HEIGHT + 45,
        )
        bee.p0, bee.p1, bee.p2, bee.p3 = p0, p1, p2, p3
        bee.shots_left = 2 if (bee.kind == "boss" or self.stage >= 3) else 1
        bee.next_shot_t = random.uniform(0.25, 0.55)

    def _damage_player(self) -> None:
        if self.invuln_timer > 0 or self.state != STATE_PLAYING:
            return
        if self.has_shield:
            self.has_shield = False
            self.invuln_timer = 1.4
            self._spawn_ring(self.player_x, self.player_y, 68, COLOR_CYAN, 0.3, width=3.0)
            self._spawn_explosion(self.player_x, self.player_y, [COLOR_CYAN, "#ffffff", "#3898ff"], count=20, speed=180)
            self._spawn_text(self.player_x, self.player_y - 26, "護盾抵擋!", COLOR_CYAN)
            self._trigger_shake(4.5, 0.18)
            self.sound.play("hit_armor")
            return

        self.lives -= 1
        self.combo_count = 0
        self.double_timer = 0.0
        self._spawn_ring(self.player_x, self.player_y, 88, "#ff6824", 0.45, width=4.0, fill_fire=True)
        self._spawn_explosion(
            self.player_x, self.player_y, ["#ffffff", COLOR_GOLD, "#ff6b35", COLOR_RED], count=32, speed=240
        )
        self._trigger_shake(9.0, 0.35)
        if self.lives <= 0:
            self.sound.play("game_over")
            self.state = STATE_GAME_OVER
            self._save_high_score()
            self.bullets = [b for b in self.bullets if not b.from_player]
        else:
            self.sound.play("player_hit")
            self.invuln_timer = 2.4
            self.player_x = GAME_WIDTH / 2.0
            self.player_y = float(PLAYER_Y)
            # 清除貼身敵彈，避免重生立刻再死
            self.bullets = [
                b for b in self.bullets if b.from_player or b.y < self.player_y - 140
            ]

    def _maybe_drop_powerup(self, bee: Bee) -> None:
        chance = 0.24 if bee.kind == "boss" else (0.09 if bee.state == "diving" else 0.03)
        if random.random() > chance:
            return
        roll = random.random()
        if roll < 0.14 and self.lives < 5:
            kind = "life"
        elif roll < 0.56:
            kind = "double"
        else:
            kind = "shield"
        self.powerups.append(PowerUp(x=bee.x, y=bee.y, vy=135.0, kind=kind))

    # ------------------------------------------------------------------
    # 主更新邏輯
    # ------------------------------------------------------------------
    def _update(self, dt: float) -> None:
        self.global_time += dt

        # 捲動背景（城市空拍 / 備援星空）
        scroll_mult = 2.6 if self.state == STATE_STAGE_CLEAR else 1.0
        if "raiden_bg" in self.sprites:
            bg_h = self.sprites["raiden_bg"].height()
            self.bg_scroll = (self.bg_scroll + 86.0 * scroll_mult * dt) % bg_h
        for s in self.stars:
            s.y += s.speed * scroll_mult * dt
            if s.y > GAME_HEIGHT + 4:
                s.y = -4
                s.x = random.uniform(0, GAME_WIDTH)

        # 粒子、衝擊波環與浮動文字
        for p in self.particles:
            p.x += p.vx * dt
            p.y += p.vy * dt
            p.vx *= 0.96
            p.vy *= 0.96
            p.life -= dt
        self.particles = [p for p in self.particles if p.life > 0]

        for ring in self.rings:
            ring.life -= dt
            progress = 1.0 - max(0.0, ring.life / ring.max_life)
            ring.radius = 6.0 + (ring.max_radius - 6.0) * (1.0 - (1.0 - progress) ** 2)
        self.rings = [r for r in self.rings if r.life > 0]

        if self.bomb_flash > 0:
            self.bomb_flash = max(0.0, self.bomb_flash - dt)

        for ft in self.floating_texts:
            ft.y -= 36.0 * dt
            ft.life -= dt
        self.floating_texts = [ft for ft in self.floating_texts if ft.life > 0]

        if self.shake_timer > 0:
            self.shake_timer = max(0.0, self.shake_timer - dt)
            if self.shake_timer == 0:
                self.shake_amp = 0.0

        if self.paused:
            return

        if self.state == STATE_TITLE:
            self.wave_time += dt
            for bee in self.bees:
                cols = 4 if bee.kind == "boss" else 6
                bee.x, bee.y = self._slot_position(bee.row, bee.col, total_cols=cols, base_y=185)
            return

        if self.state == STATE_STAGE_CLEAR:
            self.stage_clear_timer -= dt
            if self.stage_clear_timer <= 0:
                self.stage += 1
                self.state = STATE_PLAYING
                self._spawn_wave()
            return

        if self.state == STATE_GAME_OVER:
            self.wave_time += dt
            # 讓場上的小蜜蜂仍緩慢飄動，畫面更有生氣
            for bee in self.bees:
                if bee.state == "formation":
                    bee.x, bee.y = self._slot_position(bee.row, bee.col)
            return

        # ---------------- STATE_PLAYING ----------------
        self.wave_time += dt
        if self.invuln_timer > 0:
            self.invuln_timer = max(0.0, self.invuln_timer - dt)
        if self.shoot_cooldown > 0:
            self.shoot_cooldown = max(0.0, self.shoot_cooldown - dt)
        if self.double_timer > 0:
            self.double_timer = max(0.0, self.double_timer - dt)
        if self.combo_timer > 0:
            self.combo_timer -= dt
            if self.combo_timer <= 0:
                self.combo_count = 0

        # 玩家四向移動（雷電手感：↑↓←→ 或 WASD）
        move_x = 0.0
        move_y = 0.0
        if "left" in self.keys or "a" in self.keys:
            move_x -= 1.0
        if "right" in self.keys or "d" in self.keys:
            move_x += 1.0
        if "up" in self.keys or "w" in self.keys:
            move_y -= 1.0
        if "down" in self.keys or "s" in self.keys:
            move_y += 1.0
        if move_x != 0.0 and move_y != 0.0:
            inv = 0.70710678
            move_x *= inv
            move_y *= inv
        player_speed = 340.0
        self.player_x += move_x * player_speed * dt
        self.player_y += move_y * (player_speed * 0.88) * dt
        self.player_x = max(PLAY_LEFT + 34, min(PLAY_RIGHT - 34, self.player_x))
        self.player_y = max(HUD_TOP + 130, min(GAME_HEIGHT - HUD_BOTTOM - 36, self.player_y))

        # 玩家射擊與紫電追蹤雷射（雙發強化期間自動鎖定最近敵人）
        self.homing_target = None
        if "space" in self.keys:
            if self.shoot_cooldown <= 0:
                self._fire_player_weapon()
            if self.double_timer > 0 and self.bees:
                target_bee = min(
                    self.bees,
                    key=lambda b: math.hypot(b.x - self.player_x, b.y - self.player_y),
                )
                self.homing_target = (target_bee.x, target_bee.y)
                self.homing_tick -= dt
                if self.homing_tick <= 0:
                    self.homing_tick = 0.22
                    target_bee.hp -= 1
                    target_bee.hit_flash = 0.09
                    self._spawn_explosion(target_bee.x, target_bee.y, ["#ff7aff", "#c24dff", "#ffffff"], count=4, speed=90)
                    if target_bee.hp <= 0:
                        self.bees.remove(target_bee)
                        is_div = target_bee.state in ("diving", "telegraph", "returning")
                        pts = target_bee.points_dive if is_div else target_bee.points_form
                        self._add_score(pts)
                        self._spawn_text(target_bee.x, target_bee.y - 8, f"+{pts}", "#f0a8ff", life=0.65)
                        self._spawn_ring(target_bee.x, target_bee.y, 44, "#ff6b2e", 0.30, width=3.0, fill_fire=True)
                        self._spawn_explosion(target_bee.x, target_bee.y, ["#ffffff", COLOR_GOLD, "#ff6b2e"], count=14, speed=170)
                        self._maybe_drop_powerup(target_bee)
                        self.sound.play("boss_die" if target_bee.kind == "boss" else "enemy_die")
                    else:
                        self.sound.play("hit_armor")

        # 更新蜜蜂
        formation_ready = all(b.state != "entering" for b in self.bees)
        for bee in self.bees:
            if bee.hit_flash > 0:
                bee.hit_flash = max(0.0, bee.hit_flash - dt)

            if bee.state == "entering":
                if bee.enter_delay > 0:
                    bee.enter_delay -= dt
                    continue
                bee.state_t += dt / bee.duration
                target = self._slot_position(bee.row, bee.col)
                bee.p3 = target
                if bee.state_t >= 1.0:
                    bee.x, bee.y = target
                    bee.state = "formation"
                    bee.state_t = 0.0
                else:
                    # 緩動曲線讓進場更順暢
                    ease = 1.0 - (1.0 - bee.state_t) ** 2
                    bee.x, bee.y = cubic_bezier(ease, bee.p0, bee.p1, bee.p2, bee.p3)

            elif bee.state == "formation":
                bee.x, bee.y = self._slot_position(bee.row, bee.col)

            elif bee.state == "telegraph":
                fx, fy = self._slot_position(bee.row, bee.col)
                bee.x = fx + math.sin(self.global_time * 58.0) * 4.5
                bee.y = fy - 4.0
                bee.state_t += dt
                if bee.state_t >= bee.duration:
                    self._begin_bee_dive_path(bee)

            elif bee.state == "diving":
                bee.state_t += dt / bee.duration
                if bee.state_t >= 1.0 or bee.y > GAME_HEIGHT + 36:
                    bee.state = "returning"
                    bee.state_t = 0.0
                    bee.duration = 0.85
                    bee.x = max(PLAY_LEFT + 30, min(PLAY_RIGHT - 30, bee.x))
                    bee.y = -32.0
                    bee.p0 = (bee.x, bee.y)
                    tx, ty = self._slot_position(bee.row, bee.col)
                    bee.p1 = (bee.x, 40.0)
                    bee.p2 = (tx, max(60.0, ty - 50.0))
                    bee.p3 = (tx, ty)
                else:
                    bee.x, bee.y = cubic_bezier(bee.state_t, bee.p0, bee.p1, bee.p2, bee.p3)
                    if bee.shots_left > 0 and bee.state_t >= bee.next_shot_t and bee.y < self.player_y - 120:
                        self._enemy_fire(bee, aimed=True)
                        bee.shots_left -= 1
                        bee.next_shot_t += random.uniform(0.22, 0.34)

            elif bee.state == "returning":
                bee.state_t += dt / bee.duration
                target = self._slot_position(bee.row, bee.col)
                bee.p3 = target
                if bee.state_t >= 1.0:
                    bee.x, bee.y = target
                    bee.state = "formation"
                    bee.state_t = 0.0
                else:
                    bee.x, bee.y = cubic_bezier(bee.state_t, bee.p0, bee.p1, bee.p2, bee.p3)

        # 觸發俯衝攻擊
        if formation_ready or len(self.bees) <= 10:
            self.dive_cooldown -= dt
            if self.dive_cooldown <= 0:
                self._launch_dive()
                few_bonus = 0.55 if len(self.bees) <= 8 else 1.0
                base = max(0.75, 2.05 - self.stage * 0.14) * few_bonus
                self.dive_cooldown = random.uniform(base * 0.72, base * 1.25)

        # 隊形中偶爾偷射冷槍
        if formation_ready and random.random() < min(0.022, 0.005 + self.stage * 0.0022) * (dt * 60):
            form_bees = [b for b in self.bees if b.state == "formation"]
            if form_bees:
                shooter = random.choice(form_bees)
                self._enemy_fire(shooter, aimed=False)

        # 更新子彈
        for b in self.bullets:
            b.x += b.vx * dt
            b.y += b.vy * dt
        self.bullets = [
            b
            for b in self.bullets
            if -24 <= b.y <= GAME_HEIGHT + 24 and -24 <= b.x <= GAME_WIDTH + 24
        ]

        # 更新道具
        for pu in self.powerups:
            pu.y += pu.vy * dt
            pu.age += dt
        kept_pu: List[PowerUp] = []
        for pu in self.powerups:
            if abs(pu.x - self.player_x) < 32 and abs(pu.y - self.player_y) < 32:
                self.sound.play("powerup")
                if pu.kind == "double":
                    self.double_timer = 10.0
                    self._spawn_text(pu.x, pu.y - 12, "紫電追蹤雷射 10s!", "#f59bff")
                elif pu.kind == "shield":
                    self.has_shield = True
                    self._spawn_text(pu.x, pu.y - 12, "能量護盾!", COLOR_CYAN)
                else:
                    self.lives = min(5, self.lives + 1)
                    self._spawn_text(pu.x, pu.y - 12, "生命 +1!", COLOR_GREEN)
                self._add_score(250)
                continue
            if pu.y <= GAME_HEIGHT + 24:
                kept_pu.append(pu)
        self.powerups = kept_pu

        # 碰撞檢測：玩家子彈 vs 蜜蜂
        alive_bees: List[Bee] = []
        remaining_bullets: List[Bullet] = []
        dead_set: set[int] = set()

        for bullet in self.bullets:
            if not bullet.from_player:
                remaining_bullets.append(bullet)
                continue
            hit = False
            for idx, bee in enumerate(self.bees):
                if idx in dead_set:
                    continue
                rad_x = 26 if bee.kind == "boss" else 22
                rad_y = 19 if bee.kind == "boss" else 16
                if abs(bullet.x - bee.x) <= rad_x and abs(bullet.y - bee.y) <= rad_y:
                    hit = True
                    self.shots_hit += 1
                    bee.hp -= 1
                    if bee.hp > 0:
                        bee.hit_flash = 0.12
                        self._spawn_explosion(bullet.x, bullet.y, [COLOR_CYAN, "#ffffff", "#b44dff"], count=7, speed=110)
                        self.sound.play("hit_armor")
                    else:
                        dead_set.add(idx)
                        is_diving = bee.state in ("diving", "telegraph", "returning")
                        pts = bee.points_dive if is_diving else bee.points_form
                        if is_diving:
                            self.combo_count += 1
                            self.combo_timer = 2.8
                            if self.combo_count >= 2:
                                bonus = min(400, (self.combo_count - 1) * 80)
                                pts += bonus
                                label = f"+{pts} x{self.combo_count}"
                            else:
                                label = f"+{pts}"
                            self._spawn_text(bee.x, bee.y - 8, label, COLOR_GOLD)
                        else:
                            self._spawn_text(bee.x, bee.y - 6, f"+{pts}", "#dce8ff", life=0.58)
                        self._add_score(pts)
                        self._maybe_drop_powerup(bee)
                        if bee.kind == "boss":
                            self._spawn_ring(bee.x, bee.y, 64, "#ff6824", 0.42, width=4.0, fill_fire=True)
                            self._spawn_ring(bee.x, bee.y, 44, "#ff3b2e", 0.30, width=2.5)
                            self._spawn_explosion(
                                bee.x, bee.y, [COLOR_GOLD, "#ff7b29", COLOR_RED, "#ffffff"], count=26, speed=210
                            )
                            self._trigger_shake(5.0, 0.18)
                            self.sound.play("boss_die")
                        elif bee.kind == "wasp":
                            self._spawn_ring(bee.x, bee.y, 42, "#ff6824", 0.30, width=2.5, fill_fire=True)
                            self._spawn_explosion(
                                bee.x, bee.y, [COLOR_RED, "#ff9e2c", COLOR_GOLD, "#ffffff"], count=16, speed=165
                            )
                            self.sound.play("enemy_die")
                        else:
                            self._spawn_ring(bee.x, bee.y, 36, "#ff8b2e", 0.26, width=2.0, fill_fire=True)
                            self._spawn_explosion(
                                bee.x, bee.y, [COLOR_GOLD, "#ff6824", "#ffffff"], count=14, speed=150
                            )
                            self.sound.play("enemy_die")
                    break
            if not hit:
                remaining_bullets.append(bullet)

        self.bees = [b for i, b in enumerate(self.bees) if i not in dead_set]
        self.bullets = remaining_bullets

        # 碰撞檢測：敵彈 / 蜜蜂撞擊 vs 玩家
        kept_bullets: List[Bullet] = []
        for bullet in self.bullets:
            if bullet.from_player:
                kept_bullets.append(bullet)
                continue
            if abs(bullet.x - self.player_x) < 16 and abs(bullet.y - self.player_y) < 18:
                self._damage_player()
                continue
            kept_bullets.append(bullet)
        self.bullets = kept_bullets

        if self.state == STATE_PLAYING:
            for bee in list(self.bees):
                if abs(bee.x - self.player_x) < 25 and abs(bee.y - self.player_y) < 24:
                    self._spawn_ring(bee.x, bee.y, 44, "#ff6824", 0.30, width=2.5, fill_fire=True)
                    self._spawn_explosion(bee.x, bee.y, [COLOR_GOLD, COLOR_RED, "#ffffff"], count=16, speed=160)
                    self.bees.remove(bee)
                    self._damage_player()
                    break

        # 關卡清除
        if self.state == STATE_PLAYING and not self.bees:
            self.state = STATE_STAGE_CLEAR
            self.stage_clear_timer = 2.1
            self.stage_bonus = 500 * self.stage
            self.bombs = min(5, self.bombs + 1)
            self._add_score(self.stage_bonus)
            self.bullets.clear()
            self.sound.play("stage_clear")

    # ------------------------------------------------------------------
    # 畫面繪製
    # ------------------------------------------------------------------
    def _draw_shadow_text(
        self,
        x: float,
        y: float,
        text: str,
        fill: str,
        font: Tuple,
        anchor: str = "center",
    ) -> None:
        self.canvas.create_text(x + 2, y + 2, text=text, fill="#090a12", font=font, anchor=anchor)
        self.canvas.create_text(x, y, text=text, fill=fill, font=font, anchor=anchor)

    def _draw_bomb_badge(self, x: float, y: float) -> None:
        """雷電風格藍橘 B 炸彈徽章。"""
        self.canvas.create_polygon(
            x - 10, y - 13, x + 10, y - 13, x + 11, y + 6, x, y + 14, x - 11, y + 6,
            fill="#1f76e8", outline="#eef4ff", width=1,
        )
        self.canvas.create_polygon(
            x - 7, y - 10, x + 7, y - 10, x + 8, y + 4, x, y + 10, x - 8, y + 4,
            fill="#2b95ff", outline="",
        )
        self.canvas.create_text(x + 1, y + 1, text="B", fill="#541b00", font=("Consolas", 13, "bold"))
        self.canvas.create_text(x, y, text="B", fill="#ffb52e", font=("Consolas", 13, "bold"))

    def _draw_homing_lightning(self, x0: float, y0: float, x1: float, y1: float) -> None:
        """雷電經典紫電追蹤光束 + 命中紫電球。"""
        segs = 11
        pts_outer: List[float] = []
        pts_inner: List[float] = []
        dx, dy = x1 - x0, y1 - y0
        dist = max(1.0, math.hypot(dx, dy))
        nx, ny = -dy / dist, dx / dist
        for i in range(segs + 1):
            t = i / segs
            jitter = 0.0 if i in (0, segs) else random.uniform(-11.0, 11.0)
            px = x0 + dx * t + nx * jitter
            py = y0 + dy * t + ny * jitter
            pts_outer.extend([px, py])
            pts_inner.extend([x0 + dx * t + nx * (jitter * 0.45), y0 + dy * t + ny * (jitter * 0.45)])
        self.canvas.create_line(*pts_outer, fill="#b82eff", width=9, capstyle="round", joinstyle="round")
        self.canvas.create_line(*pts_outer, fill="#f078ff", width=4, capstyle="round", joinstyle="round")
        self.canvas.create_line(*pts_inner, fill="#ffffff", width=2, capstyle="round", joinstyle="round")

        # 命中點紫色電漿球
        r_orb = 14 + math.sin(self.global_time * 42.0) * 3
        self.canvas.create_oval(
            x1 - r_orb, y1 - r_orb, x1 + r_orb, y1 + r_orb, fill="#d45eff", outline="#ffffff", width=2
        )
        self.canvas.create_oval(x1 - 7, y1 - 7, x1 + 7, y1 + 7, fill="#ffffff", outline="")

    def _draw_bee_shadow(self, bee: Bee, ox: float, oy: float) -> None:
        wing_frame = int(self.global_time * 7.5 + bee.col * 0.5 + bee.row * 0.3) % 2
        if bee.kind == "boss":
            key = f"boss_{'full' if bee.hp >= 2 else 'dmg'}_{wing_frame}"
        elif bee.kind == "wasp":
            key = f"wasp_{wing_frame}"
        else:
            key = f"drone_{wing_frame}"
        sh_key = f"shadow_{key}"
        if sh_key in self.sprites:
            self.canvas.create_image(bee.x + ox + 32, bee.y + oy + 40, image=self.sprites[sh_key])

    def _draw_bee(self, bee: Bee, ox: float, oy: float) -> None:
        wing_frame = int(self.global_time * 7.5 + bee.col * 0.5 + bee.row * 0.3) % 2
        if bee.kind == "boss":
            key = f"boss_{'full' if bee.hp >= 2 else 'dmg'}_{wing_frame}"
        elif bee.kind == "wasp":
            key = f"wasp_{wing_frame}"
        else:
            key = f"drone_{wing_frame}"

        x = bee.x + ox
        y = bee.y + oy

        # 俯衝預告光環
        if bee.state == "telegraph":
            r = 24 + math.sin(self.global_time * 40.0) * 4
            self.canvas.create_oval(x - r, y - r, x + r, y + r, outline=COLOR_GOLD, width=2)

        self.canvas.create_image(x, y, image=self.sprites[key])

        if bee.hit_flash > 0:
            self.canvas.create_oval(x - 18, y - 14, x + 18, y + 14, outline="#ffffff", width=3)

    def _draw_hud(self) -> None:
        # 雷電經典懸浮式無邊框街機 HUD（直接疊在城市空拍上）
        self._draw_shadow_text(22, 18, "1UP", "#ff5252", ("Consolas", 13, "bold"), anchor="w")
        self._draw_shadow_text(22, 42, f"{self.score:06d}", COLOR_TEXT, ("Consolas", 18, "bold"), anchor="w")

        self._draw_shadow_text(GAME_WIDTH / 2, 18, "HIGH-SCORE", "#ff4242", ("Consolas", 13, "bold"))
        self._draw_shadow_text(GAME_WIDTH / 2, 42, f"{self.high_score:06d}", COLOR_GOLD, ("Consolas", 18, "bold"))

        self._draw_shadow_text(GAME_WIDTH - 22, 18, "STAGE", COLOR_CYAN, ("Consolas", 13, "bold"), anchor="e")
        self._draw_shadow_text(GAME_WIDTH - 22, 42, f"{self.stage:02d}", COLOR_TEXT, ("Consolas", 18, "bold"), anchor="e")

        # 顯示製作者識別資訊（半透明底條確保在屋頂背景上清晰易讀）
        self.canvas.create_rectangle(
            GAME_WIDTH / 2 - 126, HUD_TOP - 2, GAME_WIDTH / 2 + 126, HUD_TOP + 16,
            fill="#0b1024", outline="#2e3e6e", width=1, stipple="gray50",
        )
        self.canvas.create_text(
            GAME_WIDTH / 2,
            HUD_TOP + 7,
            text="Made by Antigravity · Gemini Helium",
            fill="#cfe0ff",
            font=("Consolas", 8, "bold"),
        )

        # 左下角：雷電經典 [B] 炸彈徽章 + 迷你生命戰機
        for i in range(self.bombs):
            self._draw_bomb_badge(26 + i * 28, GAME_HEIGHT - 22)
        for i in range(self.lives):
            self.canvas.create_image(26 + i * 32, GAME_HEIGHT - 54, image=self.sprites["life_icon"])

        # 左側雷電風六角形狀態圖示（提示 B 炸彈與強化狀態）
        if self.double_timer > 0:
            self.canvas.create_rectangle(
                GAME_WIDTH / 2 - 66, GAME_HEIGHT - 36, GAME_WIDTH / 2 + 66, GAME_HEIGHT - 12,
                fill="#1d0d33", outline="#e875ff", width=2,
            )
            self.canvas.create_text(
                GAME_WIDTH / 2,
                GAME_HEIGHT - 24,
                text=f"紫電雷射 {self.double_timer:0.1f}s",
                fill="#f5b0ff",
                font=("Microsoft JhengHei UI", 10, "bold"),
            )
        if self.has_shield:
            self._draw_shadow_text(
                GAME_WIDTH / 2,
                GAME_HEIGHT - 48,
                "護盾 ON",
                COLOR_CYAN,
                ("Microsoft JhengHei UI", 10, "bold"),
            )

        sound_txt = "M:靜音中" if self.sound.muted else "M:音效開"
        self._draw_shadow_text(
            GAME_WIDTH - 16,
            GAME_HEIGHT - 22,
            f"B:炸彈  P:暫停  {sound_txt}",
            "#dce6ff",
            ("Microsoft JhengHei UI", 9, "bold"),
            anchor="e",
        )

    def _draw_overlay_box(self, y0: float, y1: float) -> None:
        self.canvas.create_rectangle(
            64, y0, GAME_WIDTH - 64, y1, fill="#090f24", outline="#4a6bb5", width=2, stipple="gray75"
        )
        self.canvas.create_rectangle(
            68, y0 + 4, GAME_WIDTH - 68, y1 - 4, fill="", outline="#1f315c", width=1
        )

    def _render(self) -> None:
        self.canvas.delete("all")

        ox = random.uniform(-self.shake_amp, self.shake_amp) if self.shake_timer > 0 else 0.0
        oy = random.uniform(-self.shake_amp, self.shake_amp) if self.shake_timer > 0 else 0.0

        # 捲動雷電城市空拍背景（或備援星空）
        if "raiden_bg" in self.sprites:
            bg_img = self.sprites["raiden_bg"]
            bg_h = bg_img.height()
            y_pos = self.bg_scroll + oy * 0.35
            self.canvas.create_image(ox * 0.35, y_pos, image=bg_img, anchor="nw")
            self.canvas.create_image(ox * 0.35, y_pos - bg_h, image=bg_img, anchor="nw")
        else:
            for s in self.stars:
                twinkle = 0.65 + 0.35 * math.sin(self.global_time * 4.0 + s.twinkle_phase)
                if twinkle < 0.42:
                    continue
                r = s.size
                self.canvas.create_rectangle(
                    s.x - r * 0.5, s.y - r * 0.5, s.x + r * 0.5, s.y + r * 0.5, fill=s.color, outline=""
                )

        # 雷電特色：先畫地面偏移陰影（營造高空飛行立體感）
        for bee in self.bees:
            self._draw_bee_shadow(bee, ox, oy)
        if self.state in (STATE_PLAYING, STATE_STAGE_CLEAR) and "player_shadow" in self.sprites:
            blink_hide = self.invuln_timer > 0 and int(self.global_time * 18) % 2 == 0
            if not blink_hide:
                self.canvas.create_image(
                    self.player_x + ox + 36, self.player_y + oy + 44, image=self.sprites["player_shadow"]
                )

        # 敵機（老鷹）
        for bee in self.bees:
            self._draw_bee(bee, ox, oy)

        # 道具
        for pu in self.powerups:
            pulse = 14 + math.sin(pu.age * 9.0) * 2
            if pu.kind == "double":
                col, label = "#ee7aff", "P"
            elif pu.kind == "shield":
                col, label = COLOR_CYAN, "S"
            else:
                col, label = COLOR_GREEN, "+"
            px, py = pu.x + ox, pu.y + oy
            self.canvas.create_oval(px - pulse, py - pulse, px + pulse, py + pulse, fill="#111b3a", outline=col, width=2)
            self.canvas.create_text(px, py, text=label, fill=col, font=("Consolas", 13, "bold"))

        # 紫電追蹤雷射（強化狀態按住發射時）
        if self.state == STATE_PLAYING and self.homing_target is not None:
            self._draw_homing_lightning(
                self.player_x + ox, self.player_y - 24 + oy,
                self.homing_target[0] + ox, self.homing_target[1] + oy,
            )

        # 子彈（雷電經典青白紫尾電漿彈）
        for b in self.bullets:
            bx, by = b.x + ox, b.y + oy
            if b.from_player:
                # 外層電漿紫藍光暈
                self.canvas.create_oval(bx - 5, by - 12, bx + 5, by + 13, fill="#7c5cff", outline="")
                # 中層電光青
                self.canvas.create_oval(bx - 4, by - 14, bx + 4, by + 8, fill="#3be8ff", outline="")
                # 內層純白尖芯
                self.canvas.create_oval(bx - 2, by - 15, bx + 2, by + 3, fill="#ffffff", outline="")
            else:
                self.canvas.create_oval(bx - 5, by - 5, bx + 5, by + 5, fill=COLOR_RED, outline="#fff0f4", width=1)

        # 玩家戰機
        if self.state in (STATE_PLAYING, STATE_STAGE_CLEAR):
            blink_hide = self.invuln_timer > 0 and int(self.global_time * 18) % 2 == 0
            if not blink_hide:
                pframe = int(self.global_time * 14) % 2
                px, py = self.player_x + ox, self.player_y + oy
                if self.has_shield:
                    r = 42 + math.sin(self.global_time * 8.0) * 2
                    self.canvas.create_oval(px - r, py - r, px + r, py + r, outline=COLOR_CYAN, width=2)
                self.canvas.create_image(px, py, image=self.sprites[f"player_{pframe}"])

        # 雷電風橘紅衝擊波環與爆炸火球
        for ring in self.rings:
            ratio = max(0.0, ring.life / ring.max_life)
            rx, ry = ring.x + ox, ring.y + oy
            r = ring.radius
            if ring.fill_fire and ratio > 0.35:
                fr = r * 0.62 * ratio
                self.canvas.create_oval(rx - fr, ry - fr, rx + fr, ry + fr, fill="#ff9e2c", outline="")
                f2 = fr * 0.62
                self.canvas.create_oval(rx - f2, ry - f2, rx + f2, ry + f2, fill="#fff299", outline="")
            w_line = max(1, int(ring.width * ratio + 0.5))
            self.canvas.create_oval(rx - r, ry - r, rx + r, ry + r, outline=ring.color, width=w_line)

        # 粒子
        for p in self.particles:
            ratio = max(0.0, p.life / p.max_life)
            r = p.size * ratio
            px, py = p.x + ox, p.y + oy
            self.canvas.create_rectangle(px - r, py - r, px + r, py + r, fill=p.color, outline="")

        # 炸彈閃光
        if self.bomb_flash > 0:
            self.canvas.create_rectangle(
                0, 0, GAME_WIDTH, GAME_HEIGHT,
                fill="#ffe5aa", outline="", stipple="gray25",
            )

        # 浮動分數文字
        for ft in self.floating_texts:
            self._draw_shadow_text(ft.x + ox, ft.y + oy, ft.text, ft.color, ("Consolas", 11, "bold"))

        self._draw_hud()

        # 狀態覆蓋畫面
        if self.state == STATE_TITLE:
            self._draw_overlay_box(322, 650)
            self._draw_shadow_text(
                GAME_WIDTH / 2, 368, "小 蜜 蜂 × 雷 電", COLOR_GOLD, ("Microsoft JhengHei UI", 30, "bold")
            )
            self._draw_shadow_text(
                GAME_WIDTH / 2, 408, "RAIDEN EAGLE EDITION", COLOR_CYAN, ("Consolas", 13, "bold")
            )
            self._draw_shadow_text(
                GAME_WIDTH / 2, 434, "我是 Antigravity（Gemini Helium）", "#a8ccff", ("Microsoft JhengHei UI", 10, "bold")
            )
            self.canvas.create_text(
                GAME_WIDTH / 2,
                492,
                text="方向鍵 / WASD：四向自由移動\n空白鍵 Space：青紫電漿彈（按住連發）\nB / X：雷電轟炸（清彈＋全體重擊）",
                fill=COLOR_TEXT,
                font=("Microsoft JhengHei UI", 11),
                justify="center",
            )
            self.canvas.create_text(
                GAME_WIDTH / 2,
                560,
                text="P 紫電追蹤雷射   S 能量護盾   + 額外生命",
                fill="#e2c8ff",
                font=("Microsoft JhengHei UI", 10, "bold"),
            )
            if int(self.global_time * 2.5) % 2 == 0:
                self._draw_shadow_text(
                    GAME_WIDTH / 2,
                    612,
                    "按 Enter 或 空白鍵 開始遊戲",
                    COLOR_GREEN,
                    ("Microsoft JhengHei UI", 14, "bold"),
                )

        elif self.state == STATE_STAGE_CLEAR:
            self._draw_overlay_box(300, 440)
            acc = int((self.shots_hit / self.shots_fired) * 100) if self.shots_fired > 0 else 0
            self.canvas.create_text(
                GAME_WIDTH / 2,
                342,
                text=f"關卡 {self.stage} 清除！",
                fill=COLOR_GOLD,
                font=("Microsoft JhengHei UI", 26, "bold"),
            )
            self.canvas.create_text(
                GAME_WIDTH / 2,
                386,
                text=f"過關獎勵 +{self.stage_bonus}   命中率 {acc}%",
                fill=COLOR_CYAN,
                font=("Microsoft JhengHei UI", 12, "bold"),
            )
            self.canvas.create_text(
                GAME_WIDTH / 2,
                416,
                text=f"準備進入關卡 {self.stage + 1}...",
                fill=COLOR_TEXT,
                font=("Microsoft JhengHei UI", 11),
            )

        elif self.state == STATE_GAME_OVER:
            self._draw_overlay_box(270, 480)
            self.canvas.create_text(
                GAME_WIDTH / 2,
                320,
                text="遊戲結束",
                fill=COLOR_RED,
                font=("Microsoft JhengHei UI", 30, "bold"),
            )
            self.canvas.create_text(
                GAME_WIDTH / 2,
                366,
                text=f"最終分數：{self.score:06d}\n最高紀錄：{self.high_score:06d}\n到達關卡：{self.stage}",
                fill=COLOR_TEXT,
                font=("Microsoft JhengHei UI", 13),
                justify="center",
            )
            self.canvas.create_text(
                GAME_WIDTH / 2,
                438,
                text="按 Enter 或 R 重新挑戰",
                fill=COLOR_GREEN,
                font=("Microsoft JhengHei UI", 14, "bold"),
            )

        elif self.paused:
            self._draw_overlay_box(315, 425)
            self.canvas.create_text(
                GAME_WIDTH / 2,
                355,
                text="已暫停",
                fill=COLOR_GOLD,
                font=("Microsoft JhengHei UI", 26, "bold"),
            )
            self.canvas.create_text(
                GAME_WIDTH / 2,
                396,
                text="按 P 繼續遊戲",
                fill=COLOR_TEXT,
                font=("Microsoft JhengHei UI", 12),
            )

    # ------------------------------------------------------------------
    # 主迴圈
    # ------------------------------------------------------------------
    def _loop(self) -> None:
        if not self.running:
            return
        now = time.perf_counter()
        dt = min(0.05, max(0.001, now - self._last_frame))
        self._last_frame = now

        self._update(dt)
        self._render()

        self.root.after(16, self._loop)

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    BeeGame().run()
