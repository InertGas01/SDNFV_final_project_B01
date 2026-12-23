# SDNFV Final Project — B01: Abstractions for Network Update

重現 SIGCOMM 2012 論文 *Abstractions for Network Update*（Reitblatt et al.）Table 2 中 **Fat Tree × Routing** 的 2PC 與 Subset 更新效能，並針對論文未深究的「舊規則清理階段」進行系統性延伸實驗：包含 OpenFlow Soft Timeout（`idle_timeout`）設定時機實測，以及基於 Edge 交換機優先權遮蔽（`ADD_ABOVE`）與封包計數器的逐 Pair 清理機制（`--cleanup counter`），評估其對一致性、流表開銷（Overhead / Extra Rule-Seconds）與控制器訊息數的影響。詳細實驗設計見 [`reproduction-plan.md`](reproduction-plan.md)。

## 專案結構

```
.
├── Dockerfile                  # Ubuntu 22.04 + Mininet + OVS 2.17 + os-ken 環境
├── pytest.ini                  # pytest 路徑設定
├── reproduction-plan.md        # 實驗設計與分工規劃
├── src/
│   ├── topo/fattree.py         # Fat Tree 拓撲（dev: 20 sw/16 hosts, paper: 48 sw/192 hosts）
│   ├── model/
│   │   ├── routing.py          # 決定性最短路徑與繞路計算
│   │   ├── config.py           # OpenFlow 1.3 規則與 VLAN 版本標記模型
│   │   ├── update.py           # UpdatePlan：2PC / Subset / naive 與清理模式
│   │   ├── strategy.py         # 策略與清理模式的共同入口
│   │   ├── consistency.py      # 窮舉式 per-packet consistency 檢查（模型層）
│   │   └── scenarios.py        # C0 -> C1 -> C2 情境產生器（hosts / routes / both）
│   ├── sim/
│   │   ├── metrics.py          # 離線流表模擬與 Ops / Overhead 計算
│   │   ├── run_sim.py          # 多 seed 離線批次實驗腳本
│   │   └── check_consistency.py # 模型層一致性檢查批次腳本
│   ├── ctrl/
│   │   ├── update_app.py       # os-ken 控制器、流表輪詢與交叉驗證
│   │   └── run_controller.py   # os-ken 啟動入口
│   └── exp/
│       ├── run_experiment.py   # 一個指令跑完 控制器 + Mininet + 探測
│       ├── run_matrix.sh       # dev-scale 完整實驗矩陣（§4.2）
│       ├── run_arm_timing.sh   # Soft Timeout 設定時機實驗（§4.3）
│       ├── run_counter.sh      # 計數器清理實驗（§4.4）
│       ├── run_mininet.py      # Mininet 拓撲啟動與探測流程
│       ├── probe.py            # UDP 探測封包、逐跳擷取與一致性判定
│       └── summarize.py        # 彙整 Mininet 結果
├── analysis/
│   ├── plot.py                 # 讀取 results/ 產生報告與簡報圖表（含 ±1 SD 誤差棒）
│   └── figures/                # 產出之 fig1–fig4 PNG 圖檔
├── tests/
│   ├── test_baseline.py        # 拓撲、路由、手算 Overhead 與端對端單元測試
│   └── test_update_strategies.py # Subset / 清理模式 / 一致性檢查（含反例）
└── results/                    # 離線模擬 CSV/JSON 與 Mininet 交叉驗證結果
```

## 1. 離線模擬、單元測試與圖表重現（本機 Python）

不需要 Mininet 或 OVS 即可在本機執行測試、離線模擬與重繪全部報告圖表：

```
python3 -m venv .venv
source .venv/bin/activate
pip install networkx pytest matplotlib numpy pandas
```

### 執行單元測試（共 71 項）

```
pytest -v
```

### 執行離線模擬（Table 2 重現）

輸出至 `results/baseline_2pc.csv` 與 `results/baseline_2pc_summary.json`：

```
# 快速測試 dev-scale
python3 -m src.sim.run_sim --scale dev --seeds 3 --out-dir /tmp/sim

# 完整跑 dev-scale 與 paper-scale 各 10 seeds（2PC 與 Subset，約 3 分鐘）
python3 -m src.sim.run_sim --scale all --seeds 10 --strategy all
```

`--strategy` 預設為 `2pc`；`all` 另外輸出 `subset.csv`、`subset_summary.json` 與 `table2_comparison.json`。 結果會覆寫 `--out-dir`（預設 `results/`）內的同名檔案，快速測試請改用 `--out-dir /tmp/sim`。

### 模型層一致性檢查

窮舉每對 host 的封包在更新過程中所有可能看到的規則組合（dev 約 10 秒，paper 每 seed 約 3 分鐘）：

```
python3 -m src.sim.check_consistency --scale dev --seeds 10
python3 -m src.sim.check_consistency --scale paper --seeds 1
```

### 重新產生所有報告與簡報圖表（含 ±1 SD 誤差棒）

直接讀取 `results/` 內的彙整表與各 seed 原始 JSON，將四張分析圖輸出至 `analysis/figures/`：

```
python3 analysis/plot.py
```

產出圖檔對應如下：

- `analysis/figures/fig1_table2_reproduction.png`：Paper-Scale Table 2 重現（10 seeds，mean ± 1 SD）
- `analysis/figures/fig2_mininet_matrix.png`：Mininet + OVS 驗證矩陣（3 seeds，mean ± 1 SD 與違規數）
- `analysis/figures/fig3_arm_counter_tradeoff.png`：Soft Timeout 設定時機 vs. 計數器清理折衷圖（5 seeds，mean ± 1 SD）
- `analysis/figures/fig4_overhead_timeseries.png`：單次更新（C0 → C1，seed=0）額外流表規則數時間曲線

## 2. Mininet + `os-ken` 交叉驗證（Docker 環境）

為避免 WSL2 缺少 OVS kernel module 與 Python 版本相容問題，使用 `Dockerfile` 提供的固定環境（OVS 2.17 userspace 模式）。

### 建置映像檔

```
docker build -t sdnfv-b01 .
```

### 啟動容器與 OVS

```
docker run -it --rm --privileged --name sdnfv-b01-run -v "$PWD:/workspace" sdnfv-b01 bash
```

進入容器後啟動 OVS（userspace）：

```
/usr/share/openvswitch/scripts/ovs-ctl --no-ovs-vswitchd start --system-id=random
ovs-vswitchd --pidfile --detach --log-file=/var/log/openvswitch/ovs-vswitchd.log
ovs-vsctl show
```

### 單一實驗（建議）

在容器內執行，會自動啟動控制器、Mininet 與探測封包：

```
PYTHONPATH=. python3 -m src.exp.run_experiment --scenario routes --seed 0 --strategy 2pc --cleanup delete --results-dir results/mininet
```

| 參數 | 說明 |
| --- | --- |
| `--strategy` | `2pc`、`subset`、`naive`（無版本、直接覆寫，作為反例對照組） |
| `--cleanup` | `delete`（逐條刪除）、`batch`（每台交換機每個舊 VLAN 一則刪除，僅 2PC）、`idle` / `idle_half` / `idle_ingress`（Soft Timeout，分別在 ingress 切換後 D、D/2、0 秒設定，見 §3.3）、`counter`（依規則計數器逐 pair 刪除，最多等 D，見 §3.5） |
| `--idle-timeout` / `--drain` | Soft Timeout 秒數 T / 排空秒數 D，預設皆為 2 |
| `--poll-interval` | 流表輪詢間隔，預設 0.1 秒，0 為關閉 |
| `--probe-pairs` / `--probe-rate` | 探測的 host pair 數與每對每秒封包數，預設 12 / 100 |
| `--switch-gap` | 交換機之間的延遲，用來放大 naive 的 race window |
| `--sparse-pairs` / `--sparse-interval` | 額外的稀疏探測 pair 數與送封包間隔（預設 0 / 2 秒）；間隔大於 T 時，規則在兩個封包之間會閒置超過 T |
| `--link-delay-ms` | 每條交換機之間鏈路的單向延遲（netem），用來拉長封包在網路中的時間 |
| `--counter-guard` / `--counter-settle` / `--counter-poll` | `counter` 專用：舊 egress 計數追上舊 ingress 後再等多久才刪除（預設 0.5 秒）、ingress 切換後多久內不採信計數（預設 0）、讀取計數器的間隔（預設 0.1 秒） |

### 完整批次實驗重現（dev-scale）

1. **驗證矩陣（§4.2，54 次實驗，約 20 分鐘）**：

```
bash src/exp/run_matrix.sh results/mininet
PYTHONPATH=. python3 -m src.exp.summarize
```

1. **Soft Timeout 設定時機實驗（§4.3，每組 5 seeds）**：

```
bash src/exp/run_arm_timing.sh
PYTHONPATH=. python3 -m src.exp.summarize --in-dir results/mininet_arm --out results/mininet_arm_summary.csv
```

1. **Edge 計數器清理實驗（§4.4，45 次實驗，每組 5 seeds）**：

```
bash src/exp/run_counter.sh
PYTHONPATH=. python3 -m src.exp.summarize --in-dir results/mininet_counter --out results/mininet_counter_summary.csv
```

以上三組執行並彙整完成後，於本機或容器內執行 `python3 analysis/plot.py` 即可重新產出全部四張圖表。

### 手動兩個終端機

終端機 A 啟動控制器（`SDN_SCENARIO` 可設為 `routes`、`hosts`、`both`；另可設 `SDN_STRATEGY`、`SDN_CLEANUP`、`SDN_IDLE_TIMEOUT`、`SDN_POLL_INTERVAL`）：

```
PYTHONPATH=. SDN_SCALE=dev SDN_SCENARIO=routes SDN_SEED=0 python3 -m src.ctrl.run_controller
```

終端機 B 連進同一容器執行 Mininet（策略需與控制器一致；此模式不執行探測封包）：

```
docker exec -it sdnfv-b01-run bash
PYTHONPATH=. python3 -m src.exp.run_mininet --scale dev --scenario routes --seed 0 --datapath user
```

> **切換情境提醒**：每次實驗結束後，請在終端機 A 按 `Ctrl+C` 重啟控制器，再於終端機 B 執行下一個情境（兩邊的 `SDN_SCALE` / `SDN_SCENARIO` / `SDN_SEED` 需一致）。

驗證完成後結果會存於結果目錄的 `mininet_verify_<scale>_<scenario>_seed<seed>[_<strategy>_<cleanup>].json`（2PC + delete 沿用原檔名）：

- `all_exact_match`：Ops、每台交換機 Peak、最終規則數皆與模擬器一致，且沒有 OpenFlow error。`measured_ops` 是控制器實際送出的 FlowMod 數，與模擬器使用同一份 `UpdatePlan`，因此 Ops 相符主要是檢查送出流程；Peak 與最終規則數才是從交換機實測。
- `consistency`：探測封包的一致性判定（見 §3.2）。

`results/mininet_verify_dev_*_seed0.json` 是加入輪詢與探測前的 baseline 紀錄；新版結果在 `results/mininet/`。

## 3. 功能說明

### 3.1 流表輪詢（Flow-count polling）

更新期間控制器每 100 ms 對所有交換機送 `OFPAggregateStatsRequest`，並在每個 phase 結束時各取樣一次；回覆以 xid 對應，不會與其他查詢混淆。

- `timeseries_<tag>.csv`：每次取樣的時間、phase、總規則數、額外規則數、Max Overhead、各交換機規則數。
- JSON 中的 `extra_rule_seconds`：額外規則數 × 時間的積分。

### 3.2 一致性檢查（封包不得混用新舊規則）

1. **模型層**（`src/model/consistency.py`）：假設同一 phase 內各交換機的執行進度互相獨立、封包在下一次 drain 前可能停留在網路中，窮舉所有可能的轉送過程。每個封包用到的規則必須全部屬於舊 config 或全部屬於新 config。
2. **資料平面**（`src/exp/probe.py`）：host 送出帶序號的 UDP 封包，在每台交換機的出口擷取，得到每個封包實際的 `(switch, out_port, VLAN)` 序列，再與送出時允許的 config 比對。探測對象涵蓋被改道、被移除、新增（若情境中有）與不變的 pair。

| 判定 | 意義 |
| --- | --- |
| `consistent` | 完整走完單一 config 的路徑（或該 pair 在該 config 中本來就不通） |
| `mixed` | 路徑不屬於任何單一 config |
| `truncated` | 走到一半被丟棄（下一台交換機只有另一版本的規則） |
| `unexpected_drop` | 在入口就被丟棄，但 config 中應可通 |

只有全部為 `consistent` 且沒有漏擷取（`not_captured`）時才算通過。`naive` 對照組用來證明檢查真的抓得到違規。

> **修正**：原本的 2PC 在 Phase 3 同時刪除「消失的 pair」的 ingress 與 internal 規則，封包可能走到一半被丟棄（模型檢查可重現，見 `test_checker_flags_removed_pair_torn_down_in_one_phase`）。現在 ingress 先在獨立的 `phase2_retract` 刪除，drain 後才刪 internal。Ops 與 Overhead 數字不變。此處與 `reproduction-plan.md` §4.4 的 2PC 步驟 4 不同。

### 3.3 Soft Timeout

`--cleanup idle`：drain 後以相同 match / priority 重新 `ADD` 舊規則並帶 `idle_timeout`，由交換機自行移除。

- `MODIFY` 不會更新 timeout，所以必須重新 `ADD`，**每條規則仍需一則訊息**，與逐條刪除相同。
- OVS 2.17 實測：規則被取代時會沿用原本的 last-used 時間，因此 timeout 是**從最後一個封包起算，不是從設定起算**；已閒置超過 T 的規則會立刻過期。所以不能用 timeout 取代 drain，否則封包可能在途中失去規則。
- 設定時機（ingress 切換完成後多久送出 ARM）：`idle` 為 D（預設），`idle_half` 為 D/2，`idle_ingress` 為 0。提早設定時，閒置超過 T 的舊規則（稀疏的 pair）會在下一次 OVS 過期檢查（約每秒一次）時消失，途中的舊版封包因此被丟棄；仍有流量（封包間隔 < T）的 pair 不受影響。模型層以 `check_update(..., lifetime=L/D)` 表示封包最長存活時間 L：`idle_half` 等同於 D/2 的 drain，`idle_ingress` 等同於沒有 drain。實測見 §4.3。
- `batch` 以 VLAN 而非 cookie 比對：實測 OVS 的 `MODIFY` 不會改寫 cookie，以舊 cookie 刪除會誤刪仍在使用的 ingress 規則。Subset 中不變的 pair 仍使用舊 VLAN，故不支援 batch。

### 3.4 Subset

比較新舊路徑，只對新增、移除、改變的 pair 換版本；不變的 pair 保留原本的 VLAN 版本，完全不送訊息。純新增時只安裝規則，Overhead 為 0。

### 3.5 計數器清理（`--cleanup counter`）

論文只說「等在途封包處理完」（§2），沒有說怎麼知道。2PC 下每個舊版本封包都會先經過一條舊 ingress 規則（打上舊 VLAN），再經過一條舊 egress 規則（拆掉 VLAN 送到 host），兩條都在 edge switch 上。ingress 切換後不會再有新的舊版本封包，所以當某 pair 的「舊 egress 計數 ≥ 舊 ingress 計數」時，它的舊版本封包都已離開網路，可以立刻刪除該 pair 的舊規則，不必等滿 D。

- **舊 ingress 的計數要能分開**：原本用 `MODIFY` 原地改 ingress，同一個計數器會混到新舊封包。`counter` 改用 `ADD_ABOVE`：在較高 priority 加入新 ingress 規則，舊規則被遮住、計數停止，清理時再刪除。代價是每條被換版本的 ingress 多一則 `DELETE`（dev routes 2PC：1904 → 2128 則，+12%），edge switch 上的舊 ingress 也多留一段時間。
- **逐 pair 釋放**：控制器每 0.1 秒對相關 edge switch 送 `OFPFlowStatsRequest`，哪個 pair 平衡就先刪哪個 pair；沒有流量的 pair（0 = 0）在第一次讀取後就刪除。
- **退路**：遺失的封包永遠不會到 egress，計數不會平衡；ingress 已被 retract 的 pair（hosts 情境）沒有凍結的計數可比。這些 pair 等滿 D 才刪，所以最壞情況與 `delete` 相同。模型層也把它當成長度 D 的 drain 檢查（`test_counter_worst_case_is_the_drain`）。
- **OVS 的計數誤差**：實測（OVS 2.17 userspace datapath）每次更新約有 1–3% 的 pair，在釋放時舊 egress 比舊 ingress 多 1 個封包；下一次更新時同一批 pair 則是舊 ingress 比舊 egress 多 1、永遠不平衡。我們推測（未查證 OVS 原始碼）原因是：ingress 切換會讓 OVS revalidator 重新翻譯 datapath 中快取的 flow，該 flow 自上次回報後處理的封包，計數會記到**新的** ingress 規則上，但這些封包實際上帶的是舊版本。結果：(1) 這次更新的舊 ingress 少算幾個封包（不安全的方向：可能在最後幾個舊封包還在途中時就判定平衡）；(2) 下次更新時，這條規則變成舊規則，多算的封包永遠不會出現在 egress，該 pair 只能等 D。這些漏算的封包最多比最後一個有計到的封包晚一個 revalidator 週期（`other_config:max-revalidator`，預設 500 ms）進入網路，且走同一條路徑，所以 `--counter-guard` 預設在 egress 第一次追上 ingress 後再等 0.5 秒。

## 4. 結果

### 4.1 離線：重現 Table 2（paper-scale 48 switches / 192 hosts，10 seeds 平均）

Ops = install + modify + delete，取兩次更新的平均（論文未說明定義）。

| 情境 | 2PC Ops（論文） | 2PC Max OH（論文） | Subset Ops（論文） | Ops %（論文） | Subset Max OH（論文） |
| --- | --- | --- | --- | --- | --- |
| hosts | 219,699（239,830） | 83.7%（92%） | 40,979（119,003） | 18.7%（49.6%） | 16.2%（20%） |
| routes | 285,504（266,234） | 100.0%（100%） | 56,697（123,929） | 19.9%（46.5%） | 21.3%（10%） |
| both | 219,896（239,830） | 85.0%（92%） | 76,581（142,379） | 34.8%（59.4%） | 26.2%（20%） |

趨勢一致（Subset 的 Ops 與 Overhead 都明顯低於 2PC），但 **Subset Ops % 為 19–35%，低於 `reproduction-plan.md` §7 的 40–60%**；Hosts 的 2PC Overhead（83.7%）也略低於 85–95%。原因尚未驗證，可能與論文未公開的情境產生方式（受影響路徑的比例）或規則粒度有關；我們沒有為了貼近論文而調整參數。

### 4.2 Mininet：dev-scale，每組 3 seeds（每次更新平均）

| 情境 | 策略 / 清理 | 與模擬器一致 | 一致性通過 | 違規封包 | Ops | 清理訊息 | Max OH | 額外規則 × 秒 | 更新時間 (s) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| hosts | 2pc / delete | 3/3 | 3/3 | 0 | 1381 | 701.3 | 85.7% | 1022.5 | 2.61 |
| hosts | 2pc / batch | 3/3 | 3/3 | 0 | 699.5 | 19.8 | 85.7% | 976.9 | 2.39 |
| hosts | 2pc / idle | 3/3 | 3/3 | 0 | 1381 | 701.3 | 85.7% | 1033.9 | 2.66 |
| hosts | subset / delete | 3/3 | 3/3 | 0 | 288.7 | 224 | 0.0% | 0.0 | 2.2 |
| hosts | subset / idle | 3/3 | 3/3 | 0 | 288.7 | 224 | 0.0% | 0.0 | 2.21 |
| hosts | naive / — | — | 0/3 | 61 | 288.7 | — | 0.0% | 0.0 | 0.15 |
| routes | 2pc / delete | 3/3 | 3/3 | 0 | 1904 | 832 | 99.4% | 2020.8 | 2.82 |
| routes | 2pc / batch | 3/3 | 3/3 | 0 | 1092 | 20 | 99.4% | 1880.3 | 2.49 |
| routes | 2pc / idle | 3/3 | 3/3 | 0 | 1904 | 832 | 99.4% | 2038.3 | 2.87 |
| routes | subset / delete | 3/3 | 3/3 | 0 | 381.7 | 168.3 | 22.8% | 329.2 | 2.23 |
| routes | subset / idle | 3/3 | 3/3 | 0 | 381.7 | 168.3 | 22.8% | 330.5 | 2.27 |
| routes | naive / — | — | 0/3 | 79 | 274.3 | — | 1.2% | 0.0 | 0.15 |
| both | 2pc / delete | 3/3 | 3/3 | 0 | 1424.3 | 701.3 | 91.8% | 1114.9 | 2.62 |
| both | 2pc / batch | 3/3 | 3/3 | 0 | 742.8 | 19.8 | 91.8% | 1058.2 | 2.39 |
| both | 2pc / idle | 3/3 | 3/3 | 0 | 1424.3 | 701.3 | 91.8% | 1115.7 | 2.64 |
| both | subset / delete | 3/3 | 3/3 | 0 | 501.2 | 298.7 | 25.3% | 185.5 | 2.27 |
| both | subset / idle | 3/3 | 3/3 | 0 | 501.2 | 298.7 | 25.3% | 186.1 | 2.3 |
| both | naive / — | — | 0/3 | 218 | 442.2 | — | 0.0% | 0.0 | 0.21 |

- **一致性**：2PC / Subset 共 45 次實驗、477,072 個探測封包（其中 266,173 個於更新期間送出），沒有混用規則或掉包。naive 9 次全部被判定違規（358 / 46,152，皆為 truncated；per-pair 規則下新舊路徑的混用會以中途丟棄呈現）。
- **Soft Timeout（D = T = 2 秒）**：訊息數與逐條刪除相同，額外規則 × 時間也幾乎相同，沒有優勢。`batch` 的清理訊息最少（每台交換機 1 則）。此結果只量測 T = D；T > D 時，仍有流量的舊規則理論上會停留更久，尚未量測。
- naive 的 Peak 在單一 phase 內瞬間出現，不一定會被取樣到，因此不列入交叉驗證。
- 模型層檢查：2PC / Subset 在 dev 10 seeds、paper 1 seed 皆無違規，naive 皆被抓出（`results/consistency_model_*.json`）。
- 尚未執行：paper-scale 的 Mininet 實驗。

### 4.3 Mininet：Soft Timeout 設定時機（dev-scale routes、2PC，每組 5 seeds）

`bash src/exp/run_arm_timing.sh` 執行，`python3 -m src.exp.summarize --in-dir results/mininet_arm --out results/mininet_arm_summary.csv` 彙整。T = 1 秒，D = 2 秒（另註明者除外）。每次實驗探測 12 個繁忙 pair（100 pkt/s）與 48 個稀疏 pair（每 2 秒 1 個封包，間隔大於 T），並在交換機之間的鏈路加上延遲；最長路徑經過 4 條這類鏈路，300 ms 時封包最長約在網路中停留 1.2 秒。

| 清理方式 | 舊規則設定 / 刪除時間點 | 鏈路延遲 | 一致性通過 | 繁忙 pair 違規 | 稀疏 pair 違規 | 額外規則 × 秒 |
| --- | --- | --- | --- | --- | --- | --- |
| delete | D = 2 s | 0 / 100 / 300 ms | 15/15 | 0 | 0 | 1923–1928 |
| idle | D = 2 s | 0 / 100 / 300 ms | 15/15 | 0 | 0 | 1930–1933 |
| idle_half | D/2 = 1 s | 0 / 100 / 300 ms | 15/15 | 0 | 0 | 1109–1166 |
| idle_ingress | 0 s | 0 ms | 5/5 | 0 / 45,312 | 0 / 901 | 380 |
| idle_ingress | 0 s | 100 ms | 0/5 | 0 / 52,947 | 35 / 1,047 | 407 |
| idle_ingress | 0 s | 300 ms | 0/5 | 0 / 64,802 | 183 / 1,305 | 423 |
| idle_half（D = 1 s） | 0.5 s | 300 ms | 0/5 | 0 / 63,634 | 90 / 1,264 | 807 |
| delete（對照） | D = 1 s | 300 ms | 5/5 | 0 | 0 | 1110 |
| delete（對照） | D = 0.5 s | 300 ms | 0/5 | 4,190 / 45,578 | 93 / 911 | 705 |
| delete（對照） | D = 0 | 100 ms | 0/5 | 1,681 / 34,754 | 30 / 699 | 297 |
| delete（對照） | D = 0 | 300 ms | 0/5 | 8,675 / 39,607 | 164 / 793 | 295 |

- 所有違規皆為 truncated：封包在 ingress 切換前以舊版本送出，途中舊規則已過期而被丟棄。
- **繁忙 pair 從未違規**：舊規則從最後一個封包起算 T 才過期，在途封包會一直刷新它。**稀疏 pair 的違規數與「同一時間點直接刪除」幾乎相同**（35 vs 30、183 vs 164、90 vs 93）。也就是說，提早設定 timeout 只保護封包間隔小於 T 的 flow，不保護其他 flow。
- `idle_ingress` 在 0 ms 延遲下沒有違規，是因為封包在網路中只停留毫秒等級的時間，碰上過期的機率極低，並不代表安全；只要延遲達到 100 ms，5 次實驗全部違規。
- `idle_half`（D = 2 s）在 300 ms 下沒有觀察到違規：封包最長存活 1.2 s，只比 1 s 多 0.2 s。D = 1 s 的 `delete` 也沒有違規，兩者一致。把設定點移到 0.5 s（D = 1 s）後就出現違規。結論：設定在 D/2 等同於 drain 只有 D/2，是否安全取決於 D/2 是否大於封包最長存活時間。
- 額外規則 × 秒：`idle_ingress` 約為 delete（D = 2 s）的 1/5，`idle_half` 約 3/5。設定後，閒置的舊規則會在約 1 秒內過期；繁忙 pair 的舊規則則在最後一個舊封包後再停留 T。
- 模型層（`results/consistency_model_dev*.json`，dev 10 seeds）：`lifetime` = 0（任何 drain 都夠長）時，`idle_half` 一致、`idle_ingress` 全部被抓出；`lifetime` = 0.6（D/2 < L < D）時，`idle_half` 也被抓出，`idle` 與 `delete` 仍一致。

### 4.4 Mininet：計數器清理（dev-scale routes、2PC，每組 5 seeds）

`bash src/exp/run_counter.sh` 執行，`python3 -m src.exp.summarize --in-dir results/mininet_counter --out results/mininet_counter_summary.csv` 彙整。流量與 §4.3 相同（12 個繁忙 + 48 個稀疏 pair），D = 2 秒為上限。三種變體：`trust`（讀到舊 egress ≥ 舊 ingress 就刪）、`guarded`（再等 0.5 秒，預設）、`settle`（對照組：切換後 1 秒內不採信計數）。基準取自 §4.3。

| 清理方式 | 鏈路延遲 | 一致性通過 | 繁忙 pair 違規 | 稀疏 pair 違規 | 釋放時間 中位數 / 最大（s） | 退回 D 的 pair / 次更新 | 額外規則 × 秒 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| delete（D = 2 s） | 0 / 100 / 300 ms | 15/15 | 0 | 0 | 2.0 | — | 1923–1928 |
| idle_ingress | 0 / 100 / 300 ms | 5/15 | 0 | 0 / 35 / 183 | — | — | 380–423 |
| counter `trust` | 0 ms | 5/5 | 0 / 43,887 | 0 / 877 | 0.30 / 0.45 | 1.1 | 505 |
| counter `trust` | 100 ms | 5/5 | 0 / 46,919 | 0 / 941 | 0.31 / 0.52 | 1.2 | 535 |
| counter `trust` | 300 ms | **4/5** | 0 / 57,287 | **1** / 1,153 | 0.31 / 1.38 | 1.3 | 582 |
| counter `guarded` | 0 ms | 5/5 | 0 / 47,865 | 0 / 959 | 0.87 / 1.07 | 1.6 | 1106 |
| counter `guarded` | 100 ms | 5/5 | 0 / 51,045 | 0 / 1,019 | 0.86 / 1.18 | 1.7 | 1105 |
| counter `guarded` | 300 ms | 5/5 | 0 / 60,234 | 0 / 1,204 | 0.91 / 1.86 | 1.9 | 1222 |
| counter `settle` | 0 / 100 / 300 ms | 15/15 | 0 | 0 | 1.22–1.24 / 1.37–1.44 | 0.8–1.6 | 1457–1482 |

釋放時間為 ingress 切換完成後，各 pair 被刪除的時間（每次更新的中位數 / 最大值，取平均）。三種變體的 Ops 皆為 2128（delete 為 1904），Max Overhead 皆為 99.1%，與 delete 相同（瓶頸在 aggregation switch，不在多留的 ingress 規則）。

- **計數器可以取代固定的 D**：`guarded` 在 0–300 ms 延遲下都沒有違規（15/15），額外規則 × 秒約為 delete 的 57–64%。沒有流量的 pair 約在 0.6–0.9 秒時刪除；繁忙 pair 在最後一個舊封包離開後約 0.5 秒刪除，所以延遲越大，最大釋放時間越長（300 ms 時為 1.86 秒，接近 D）。
- **與 Soft Timeout 不同，稀疏 pair 也受到保護**：`idle_ingress` 在 100 / 300 ms 下有 35 / 183 個稀疏 pair 封包違規；計數器會等在途的稀疏封包到達 egress 才刪除。
- **`trust` 的唯一違規就是 §3.5 預測的情況**：一個稀疏 pair 的封包在第二次更新的 ingress 切換期間（barrier 完成前 0.08 秒）送出並打上舊版本，但沒有被記在舊 ingress 上；控制器在切換後的前幾次讀取（約 0.1–0.3 秒）就讀到「舊 egress = 舊 ingress」並刪除，封包在 300 ms 的鏈路上，到下一台交換機時舊規則已不在。0 / 100 ms 時封包很快離開，因此沒有觀察到違規。
- **少算的現象每次都出現**：第一次更新約 4–6 個 pair（共 224 個）在釋放時舊 egress 比舊 ingress 多 1（所有變體、所有延遲都有）；第二次更新約 2–3 個 pair 的舊 ingress 多 1、永遠不平衡，只能退回 D（表中「退回 D 的 pair」大多是這些）。45 次實驗中，舊 ingress 的計數在第一次讀取後**從未再增加**，表示計數延遲不是問題，問題在切換當下的計數歸屬。因此 `settle`（晚 1 秒才讀）只會讓舊規則多留，對這個誤差沒有幫助。
- 尚未量測：調小 OVS 的 `max-revalidator` 是否能縮短 guard；hosts / both 情境（被移除的 pair 只能等 D）；Subset 搭配計數器。
