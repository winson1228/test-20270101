# 小蜜蜂 × 雷電（Bee Defender - Raiden Eagle Edition）

使用 **純 Python 標準庫**（tkinter + winsound）製作的街機射擊遊戲，結合經典小蜜蜂隊形俯衝玩法與雷電風格視覺特效，免安裝任何額外套件即可直接遊玩。

## 執行方式

```bash
python bee_game.py
```

- 需求：Python 3.x（Windows 環境可完整啟用 winsound 8-bit 合成音效）

## 操作說明

| 按鍵 | 功能 |
| :--- | :--- |
| ↑ ↓ ← → 或 W A S D | 四向自由移動戰機 |
| Space（空白鍵） | 發射青紫電漿彈（按住連發） |
| B 或 X | 雷電轟炸（清除全畫面敵彈並對全體敵人造成重擊） |
| Enter | 開始遊戲 / 重新挑戰 |
| P | 暫停 / 繼續 |
| M | 靜音切換 |
| R | 重新開始 |
| Esc | 離開遊戲 |

## 遊戲特色

- **客製戰機與老鷹敵群**：銀白冰藍水晶機甲戰機（player_ship_*.png）、發光雙幀振翅老鷹敵人（eagle_*.png）與高空偏移投影（*_shadow*.png）
- **雷電風格捲動城市背景**：無縫垂直捲動的歐洲紅瓦屋頂與街道地圖（
aiden_bg.png）
- **武器與道具系統**：
  - P：解鎖 **四向散射＋紫電追蹤雷射**（10 秒，自動鎖定最近敵人）
  - S：能量護盾
  - +：額外生命（上限 5）
- **雷電轟炸與爆炸特效**：橘紅衝擊波環、火球爆炸與畫面震動
- **背景執行緒 8-bit 音效**：記憶體 WAV 動態合成（winsound 非同步播放並附 Beep 備援），不需額外音檔

## 檔案結構

- ee_game.py：主程式
- player_ship_0.png / player_ship_1.png / player_life.png / player_shadow.png：主角戰機素材
- eagle_*.png / eagle_shadow_*.png：老鷹敵人與陰影素材
- 
aiden_bg.png：捲動城市背景圖
