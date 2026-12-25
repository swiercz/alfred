# Port poprawki NVFP4 dla Bociana S na `ik_llama.cpp`

Autorski port poprawki `nvfp4_act_sat.patch` na `ik_llama.cpp` (przypięty commit `0a394f92f9a8c0d73fad6e900faef6ead4791131`), pozwalający uruchomić **Bocian S 1.01** (`Q4_K_M` + `--ple-file Bocian-S-1.01-ple-Q4_0.gguf`) z `-rtr` (repacking AVX2) oraz wbudowaną głowicą MTP (`blk.40.*`).

## Co robi `nvfp4_act_sat_ik.patch`

1. Włącza `llama_model_loader::import_expert_scales()` dla architektury `qwen4exp` (składanie tensorów `.scale` w bloki wag przed repackingiem `-rtr`).
2. Dodaje `import_nvfp4_act_limits()` wczytujące wszystkie tensory `.input_scale` (z poszanowaniem `LLAMA_NVFP4_ACT_SAT=0` i pominięciem wag FP8), z buforem F32 (~40 KB) dla per-ekspertowych `ffn_down_exps`.
3. Wstawia nasycenie aktywacji `build_act_limit()` (`[-6*448*s, +6*448*s]`) w `llm_build_lora_mm`, `build_mm_id`, `ggml_fused_up_gate` oraz obu ścieżkach `ggml_moe_up_gate`/`ggml_moe_up_gate_ext`.

## Wyniki testów (25.12, VM 107, Node 1, 14 rdzeni `24–37`)

- **Szybkość (bez MTP, `-rtr -fa 1`):** `93–100,8 tok/s` prefill (+78–92% vs mainline `52,2 tok/s`), `17,3–19,2 tok/s` decode (+41–56% vs `12,3 tok/s`), ładowanie **13 s** (vs 35 s), ciepła tura `house-control` **4,4–4,7 s** (vs 6,7 s).
- **Szybkość (wbudowane MTP `n_max=1`, wymaga `-np 1`):** `82–84 tok/s` prefill, **`21,6–25,1 tok/s`** decode (100% akceptacji w `house-control`, 85,9% średnio w 59 przypadkach), ciepła tura **3,8 s**.
- **Znalezione niuanse jakościowe (dlatego produkcyjny `bocian` na razie zostaje na mainline `c873d177`):**
  1. `ik_llama.cpp` ma domyślnie wyłączone `--parallel-tool-calls` (`-ptcall`) — dodanie tej flagi przywraca 100% na `house_shopping_many` (18/18).
  2. Wbudowane MTP `n_max=1` psuje zatrzymanie po `[MORE]` w `house_question_long` (0/3 z MTP vs 3/3 bez MTP) i wymusza `-np 1`.
  3. Składanie bardzo małych `.scale` (`6e-5..3e-4`) w skale FP16 bloków `Q6_K` (`import_expert_scales`) spycha 498/500 bloków `blk.0.ffn_down_exps` w podnormalne FP16 — w teście wszystkich 8 skilli spowodowało spadek `wingman_bridge` z 3/3 (mainline, FP32 post-matmul) do 1/3 (pozostałe 58/59 przypadków w trybie bez MTP + `-ptcall`: 100%). Docelowa poprawka przed ewentualnym przełączeniem produkcji: stosować `.scale` dla `Q6_K` w FP32 po `mul_mat` zamiast składania w FP16.
