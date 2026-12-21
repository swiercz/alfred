| model                          |       size |     params | backend    | threads |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | ------: | --------------: | -------------------: |
| llama 30B Q4_K - Medium        |   2.68 GiB |     4.76 B | CPU        |      14 |           pp512 |         63.88 ± 0.05 |
| llama 30B Q4_K - Medium        |   2.68 GiB |     4.76 B | CPU        |      14 |          pp2048 |         58.30 ± 0.02 |
| llama 30B Q4_K - Medium        |   2.68 GiB |     4.76 B | CPU        |      14 |           tg128 |         15.69 ± 0.01 |

build: ddf699022 (13555)
