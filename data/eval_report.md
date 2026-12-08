| 指标 | A 规则基线 | C 完整流水线 v1 | C 完整流水线 v2 |
|---|---|---|---|
| 样本数 | 60 | 60 | 60 |
| 类型准确率 | 93.3% | 91.7% | 100.0% |
| 宏平均召回 | 91.0% | 96.0% | 100.0% |
| 字段准确率 product | 49.1% | 100.0% | 98.2% |
| 字段准确率 quantity | 34.0% | 85.1% | 97.9% |
| 字段准确率 delivery_date | 71.9% | 87.5% | 100.0% |
| 字段准确率 country | 100.0% | 94.4% | 100.0% |
| 转人工率 | 0.0% | 0.0% | 0.0% |
| P50 延迟 | 0 ms | 3148 ms | 2249 ms |
| P95 延迟 | 0 ms | 3759 ms | 3024 ms |
| 判定路径 | - | model:60 | model:60 |
| 失败样本数 | 0 | 0 | 0 |
| 归一化缺口 | - | - | - |

## v1 与 v2 对比

| 指标 | C 完整流水线 v1 | C 完整流水线 v2 | 变化 |
|---|---|---|---|
| 类型准确率 | 91.7% | 100.0% | 改善 +8.3% |
| 宏平均召回 | 96.0% | 100.0% | 改善 +4.0% |
| 字段 product | 100.0% | 98.2% | 倒退 -1.8% |
| 字段 quantity | 85.1% | 97.9% | 改善 +12.8% |
| 字段 delivery_date | 87.5% | 100.0% | 改善 +12.5% |
| 字段 country | 94.4% | 100.0% | 改善 +5.6% |
| 转人工率 | 0.0% | 0.0% | 持平 |
| P50 延迟 | 3148 | 2249 | 改善 -899 |
| P95 延迟 | 3759 | 3024 | 改善 -735 |
| 失败样本数 | 0 | 0 | 持平 |


### A 规则基线 错判明细（72 条）

| 样本 | 字段 | 标注 | 预测 |
|---|---|---|---|
| m002 | product | stainless steel bottles | None |
| m002 | quantity | 800 | None |
| m003 | quantity | 2000 | None |
| m005 | product | acrylic display stands | None |
| m005 | quantity | 800 | None |
| m006 | quantity | 2000 | None |
| m007 | product | bamboo cutting boards | the UAE |
| m008 | product | glass candle holders | None |
| m008 | quantity | 800 | None |
| m009 | quantity | 2000 | None |
| m011 | product | ceramic mugs | None |
| m011 | quantity | 800 | None |
| m012 | quantity | 2000 | None |
| m013 | product | silicone kitchen utensils | Australia |
| m014 | product | crystal trophies | None |
| m014 | quantity | 800 | None |
| m015 | quantity | 2000 | None |
| m017 | product | bamboo cutting boards | None |
| m017 | quantity | 800 | None |
| m018 | quantity | 2000 | None |
| m019 | delivery_date | 2027-01-15 | None |
| m020 | product | 木质相框 | None |
| m020 | delivery_date | 2027-02-01 | None |
| m021 | delivery_date | 2027-02-20 | None |
| m022 | product | 不锈钢保温杯 | None |
| m022 | delivery_date | 2027-03-10 | None |
| m023 | delivery_date | 2027-03-31 | None |
| m024 | product | 水晶奖杯 | None |
| m024 | delivery_date | 2027-04-15 | None |
| m025 | delivery_date | 2027-01-15 | None |
| ... | 另有 42 条 | | |

### C 完整流水线 v1 错判明细（18 条）

| 样本 | 字段 | 标注 | 预测 |
|---|---|---|---|
| m006 | type | inquiry | chase |
| m006 | delivery_date | 2027-04-15 | 2027-04-01 |
| m007 | type | inquiry | complaint |
| m008 | country | GB | UK |
| m012 | type | inquiry | chase |
| m012 | delivery_date | 2027-04-15 | 2027-04-01 |
| m013 | type | inquiry | complaint |
| m015 | type | inquiry | chase |
| m015 | delivery_date | 2027-02-20 | 2027-02-01 |
| m018 | delivery_date | 2027-04-15 | 2027-04-01 |
| m027 | quantity | 800 | None |
| m036 | quantity | 1000 | None |
| m040 | country | AE | UAE |
| m042 | quantity | 300 | None |
| m044 | quantity | 2000 | None |
| m047 | quantity | 200 | None |
| m050 | quantity | 800 | None |
| m053 | quantity | 2000 | None |

### C 完整流水线 v2 错判明细（2 条）

| 样本 | 字段 | 标注 | 预测 |
|---|---|---|---|
| m021 | product | 陶瓷马克杯 | ceramic mugs |
| m026 | quantity | 500 | None |
