# SDNFV Final Project — B01: Abstractions for Network Update

重現 SIGCOMM 2012 論文 *Abstractions for Network Update*（Reitblatt et al.）Table 2 中 **Fat Tree × Routing** 的 2PC 與 Subset 更新效能，並以 Soft Timeout 作為舊規則清理方式的延伸實驗，評估其對流表開銷（Overhead）與控制器訊息數的影響。詳細實驗設計見 [`reproduction-plan.md`](reproduction-plan.md)。

## 專案結構

```text
.
├── Dockerfile                  # Ubuntu 22.04 + Mininet + OVS + os-ken 環境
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
│       ├── run_matrix.sh       # dev-scale 完整實驗矩陣
│       ├── run_mininet.py      # Mininet 拓撲啟動與探測流程
│       ├── probe.py            # UDP 探測封包、逐跳擷取與一致性判定
│       └── summarize.py        # 彙整 Mininet 結果
├── tests/
│   ├── test_baseline.py        # 拓撲、路由、手算 Overhead 與端對端單元測試
│   └── test_update_strategies.py # Subset / 清理模式 / 一致性檢查（含反例）
└── results/                    # 離線模擬 CSV/JSON 與 Mininet 交叉驗證結果
```

---

## 1. 離線模擬與單元測試（本機 Python）

不需要 Mininet 或 OVS 即可執行：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install networkx pytest matplotlib
```

執行單元測試：

```bash
pytest -v
```

執行離線模擬（輸出至 `results/baseline_2pc.csv` 與 `results/baseline_2pc_summary.json`）：

```bash
# 快速測試 dev-scale
python3 -m src.sim.run_sim --scale dev --seeds 3 --out-dir /tmp/sim

# 完整跑 dev-scale 與 paper-scale 各 10 seeds（2PC 與 Subset，約 3 分鐘）
python3 -m src.sim.run_sim --scale all --seeds 10 --strategy all
```

`--strategy` 預設為 `2pc`；`all` 另外輸出 `subset.csv`、`subset_summary.json` 與 `table2_comparison.json`。
結果會覆寫 `--out-dir`（預設 `results/`）內的同名檔案，快速測試請改用 `--out-dir /tmp/sim`。

模型層一致性檢查（窮舉每對 host 的封包在更新過程中所有可能看到的規則組合；dev 約 10 秒，paper 每 seed 約 3 分鐘）：

```bash
python3 -m src.sim.check_consistency --scale dev --seeds 10
python3 -m src.sim.check_consistency --scale paper --seeds 1
```

---

## 2. Mininet + `os-ken` 交叉驗證（Docker 環境）

為避免 WSL2 缺少 OVS kernel module 與 Python 版本相容問題，使用 `Dockerfile` 提供的固定環境（OVS userspace 模式）。

### 建置映像檔

```bash
docker build -t sdnfv-b01 .
```

### 啟動容器與 OVS

```bash
docker run -it --rm --privileged --name sdnfv-b01-run -v "$PWD:/workspace" sdnfv-b01 bash
```

進入容器後啟動 OVS（userspace）：

```bash
/usr/share/openvswitch/scripts/ovs-ctl --no-ovs-vswitchd start --system-id=random
ovs-vswitchd --pidfile --detach --log-file=/var/log/openvswitch/ovs-vswitchd.log
ovs-vsctl show
```

### 單一實驗（建議）

在容器內執行，會自動啟動控制器、Mininet 與探測封包：

```bash
PYTHONPATH=. python3 -m src.exp.run_experiment --scenario routes --seed 0 --strategy 2pc --cleanup delete --results-dir results/mininet
```

| 參數 | 說明 |
|---|---|
| `--strategy` | `2pc`、`subset`、`naive`（無版本、直接覆寫，作為反例對照組） |
| `--cleanup` | `delete`（逐條刪除）、`batch`（每台交換機每個舊 VLAN 一則刪除，僅 2PC）、`idle`（Soft Timeout） |
| `--idle-timeout` / `--drain` | Soft Timeout 秒數 / 排空秒數，預設皆為 2 |
| `--poll-interval` | 流表輪詢間隔，預設 0.1 秒，0 為關閉 |
| `--probe-pairs` / `--probe-rate` | 探測的 host pair 數與每對每秒封包數，預設 12 / 100 |
| `--switch-gap` | 交換機之間的延遲，用來放大 naive 的 race window |

### 完整矩陣（dev-scale，54 次實驗，約 20 分鐘）

```bash
bash src/exp/run_matrix.sh results/mininet
PYTHONPATH=. python3 -m src.exp.summarize
```

### 手動兩個終端機

終端機 A 啟動控制器（`SDN_SCENARIO` 可設為 `routes`、`hosts`、`both`；另可設 `SDN_STRATEGY`、`SDN_CLEANUP`、`SDN_IDLE_TIMEOUT`、`SDN_POLL_INTERVAL`）：

```bash
PYTHONPATH=. SDN_SCALE=dev SDN_SCENARIO=routes SDN_SEED=0 python3 -m src.ctrl.run_controller
```

終端機 B 連進同一容器執行 Mininet（策略需與控制器一致；此模式不執行探測封包）：

```bash
docker exec -it sdnfv-b01-run bash
PYTHONPATH=. python3 -m src.exp.run_mininet --scale dev --scenario routes --seed 0 --datapath user
```

> **切換情境提醒**：每次實驗結束後，請在終端機 A 按 `Ctrl+C` 重啟控制器，再於終端機 B 執行下一個情境（兩邊的 `SDN_SCALE` / `SDN_SCENARIO` / `SDN_SEED` 需一致）。

驗證完成後結果會存於結果目錄的 `mininet_verify_<scale>_<scenario>_seed<seed>[_<strategy>_<cleanup>].json`（2PC + delete 沿用原檔名）：

* `all_exact_match`：Ops、每台交換機 Peak、最終規則數皆與模擬器一致，且沒有 OpenFlow error。`measured_ops` 是控制器實際送出的 FlowMod 數，與模擬器使用同一份 `UpdatePlan`，因此 Ops 相符主要是檢查送出流程；Peak 與最終規則數才是從交換機實測。
* `consistency`：探測封包的一致性判定（見 §3.2）。

`results/mininet_verify_dev_*_seed0.json` 是加入輪詢與探測前的 baseline 紀錄；新版結果在 `results/mininet/`。

---

## 3. 功能說明

### 3.1 流表輪詢（Flow-count polling）

更新期間控制器每 100 ms 對所有交換機送 `OFPAggregateStatsRequest`，並在每個 phase 結束時各取樣一次；回覆以 xid 對應，不會與其他查詢混淆。

* `timeseries_<tag>.csv`：每次取樣的時間、phase、總規則數、額外規則數、Max Overhead、各交換機規則數。
* JSON 中的 `extra_rule_seconds`：額外規則數 × 時間的積分。

### 3.2 一致性檢查（封包不得混用新舊規則）

1. **模型層**（`src/model/consistency.py`）：假設同一 phase 內各交換機的執行進度互相獨立、封包在下一次 drain 前可能停留在網路中，窮舉所有可能的轉送過程。每個封包用到的規則必須全部屬於舊 config 或全部屬於新 config。
2. **資料平面**（`src/exp/probe.py`）：host 送出帶序號的 UDP 封包，在每台交換機的出口擷取，得到每個封包實際的 `(switch, out_port, VLAN)` 序列，再與送出時允許的 config 比對。探測對象涵蓋被改道、被移除、新增（若情境中有）與不變的 pair。

| 判定 | 意義 |
|---|---|
| `consistent` | 完整走完單一 config 的路徑（或該 pair 在該 config 中本來就不通） |
| `mixed` | 路徑不屬於任何單一 config |
| `truncated` | 走到一半被丟棄（下一台交換機只有另一版本的規則） |
| `unexpected_drop` | 在入口就被丟棄，但 config 中應可通 |

只有全部為 `consistent` 且沒有漏擷取（`not_captured`）時才算通過。`naive` 對照組用來證明檢查真的抓得到違規。

> **修正**：原本的 2PC 在 Phase 3 同時刪除「消失的 pair」的 ingress 與 internal 規則，封包可能走到一半被丟棄（模型檢查可重現，見 `test_checker_flags_removed_pair_torn_down_in_one_phase`）。現在 ingress 先在獨立的 `phase2_retract` 刪除，drain 後才刪 internal。Ops 與 Overhead 數字不變。此處與 `reproduction-plan.md` §4.4 的 2PC 步驟 4 不同。

### 3.3 Soft Timeout

`--cleanup idle`：drain 後以相同 match / priority 重新 `ADD` 舊規則並帶 `idle_timeout`，由交換機自行移除。

* `MODIFY` 不會更新 timeout，所以必須重新 `ADD`，**每條規則仍需一則訊息**，與逐條刪除相同。
* OVS 2.17 實測：規則被取代時會沿用原本的 last-used 時間，因此 timeout 是**從最後一個封包起算，不是從設定起算**；已閒置超過 T 的規則會立刻過期。所以不能用 timeout 取代 drain，否則封包可能在途中失去規則。
* `batch` 以 VLAN 而非 cookie 比對：實測 OVS 的 `MODIFY` 不會改寫 cookie，以舊 cookie 刪除會誤刪仍在使用的 ingress 規則。Subset 中不變的 pair 仍使用舊 VLAN，故不支援 batch。

### 3.4 Subset

比較新舊路徑，只對新增、移除、改變的 pair 換版本；不變的 pair 保留原本的 VLAN 版本，完全不送訊息。純新增時只安裝規則，Overhead 為 0。

---

## 4. 結果

### 4.1 離線：重現 Table 2（paper-scale 48 switches / 192 hosts，10 seeds 平均）

Ops = install + modify + delete，取兩次更新的平均（論文未說明定義）。

| 情境 | 2PC Ops（論文） | 2PC Max OH（論文） | Subset Ops（論文） | Ops %（論文） | Subset Max OH（論文） |
|---|---|---|---|---|---|
| hosts | 219,699（239,830） | 83.7%（92%） | 40,979（119,003） | 18.7%（49.6%） | 16.2%（20%） |
| routes | 285,504（266,234） | 100.0%（100%） | 56,697（123,929） | 19.9%（46.5%） | 21.3%（10%） |
| both | 219,896（239,830） | 85.0%（92%） | 76,581（142,379） | 34.8%（59.4%） | 26.2%（20%） |

趨勢一致（Subset 的 Ops 與 Overhead 都明顯低於 2PC），但 **Subset Ops % 為 19–35%，低於 `reproduction-plan.md` §7 的 40–60%**；Hosts 的 2PC Overhead（83.7%）也略低於 85–95%。原因尚未驗證，可能與論文未公開的情境產生方式（受影響路徑的比例）或規則粒度有關；我們沒有為了貼近論文而調整參數。

### 4.2 Mininet：dev-scale，每組 3 seeds（每次更新平均）

| 情境 | 策略 / 清理 | 與模擬器一致 | 一致性通過 | 違規封包 | Ops | 清理訊息 | Max OH | 額外規則 × 秒 | 更新時間 (s) |
|---|---|---|---|---|---|---|---|---|---|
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

* **一致性**：2PC / Subset 共 45 次實驗、477,072 個探測封包（其中 266,173 個於更新期間送出），沒有混用規則或掉包。naive 9 次全部被判定違規（358 / 46,152，皆為 truncated；per-pair 規則下新舊路徑的混用會以中途丟棄呈現）。
* **Soft Timeout（D = T = 2 秒）**：訊息數與逐條刪除相同，額外規則 × 時間也幾乎相同，沒有優勢。`batch` 的清理訊息最少（每台交換機 1 則）。此結果只量測 T = D；T > D 時，仍有流量的舊規則理論上會停留更久，尚未量測。
* naive 的 Peak 在單一 phase 內瞬間出現，不一定會被取樣到，因此不列入交叉驗證。
* 模型層檢查：2PC / Subset 在 dev 10 seeds、paper 1 seed 皆無違規，naive 皆被抓出（`results/consistency_model_*.json`）。
* 尚未執行：paper-scale 的 Mininet 實驗。
