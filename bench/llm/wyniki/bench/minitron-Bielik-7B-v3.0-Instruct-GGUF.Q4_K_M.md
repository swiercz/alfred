| model                          |       size |     params | backend    | threads |            test |                  t/s |
| ------------------------------ | ---------: | ---------: | ---------- | ------: | --------------: | -------------------: |
| llama 13B Q4_K - Medium        |   4.19 GiB |     7.48 B | CPU        |      14 |           pp512 |         42.99 ± 0.12 |
| llama 13B Q4_K - Medium        |   4.19 GiB |     7.48 B | CPU        |      14 |          pp2048 |         40.07 ± 0.01 |
| llama 13B Q4_K - Medium        |   4.19 GiB |     7.48 B | CPU        |      14 |           tg128 |         10.95 ± 0.03 |

build: ddf699022 (13555)
