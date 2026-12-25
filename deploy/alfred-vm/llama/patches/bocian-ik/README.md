# Port poprawki NVFP4 dla Bociana S na `ik_llama.cpp`

Autorski port poprawki `nvfp4_act_sat.patch` na `ik_llama.cpp` (przypięty commit `0a394f92f9a8c0d73fad6e900faef6ead4791131`), używany produkcyjnie w `deploy/alfred-vm/compose.yaml` (`PATCH_SET: bocian-ik`) do uruchamiania **Bocian S 1.01** (`Q4_K_M` + `--ple-file Bocian-S-1.01-ple-Q4_0.gguf`) z `-rtr` (repacking AVX2) i `--parallel-tool-calls`.

## Co robi `nvfp4_act_sat_ik.patch`

1. **`import_nvfp4_weight_scales()` (FP32 `.scale`, zero podnormalnych FP16):** zastępuje standardowe składanie `.scale` w bloki FP16 precyzyjnym skalowaniem FP32 dla wszystkich 370 tensorów z `.scale` w `qwen4exp`:
   - 250 tensorów skalarnych (`attn_*`, `ssm_out`, `ffn_*_shexp`) — mnożone w FP32 (bez ruszania wag);
   - 40 per-ekspert `ffn_down_exps` (w tym wszystkie 20 `Q6_K`, gdzie składanie w FP16 spychało 498/500 bloków w podnormalne) — mnożone per-ekspert w FP32 po `ggml_mul_mat_id` (`build_weight_scale`);
   - 80 `ffn_up_exps` / `ffn_gate_exps` (`Q4_K`, `up == gate` w 40/40 warstwach) — wyciąga $S_{\max} = \max_e s_e$ do FP32 przed `ggml_moe_up_gate`, a w bloki składa wyłącznie bezpieczny iloraz $r_e = s_e / S_{\max} \in [0{,}045, 1]$ (**0/16000 podnormalnych FP16**), zachowując w pełni scalone jądro `ggml_moe_up_gate`.
2. **`import_nvfp4_act_limits()`:** wczytuje wszystkie 370 tensorów `.input_scale` (z poszanowaniem `LLAMA_NVFP4_ACT_SAT=0` i pominięciem wag FP8), z buforem CPU F32 (~40 KB) dla per-ekspertowych `ffn_down_exps`.
3. **`build_act_limit()` / `build_weight_scale()`:** stosuje nasycenie aktywacji `[-6*448*s, +6*448*s]` i skale FP32 w `llm_build_lora_mm`, `build_mm_id`, `ggml_fused_up_gate` oraz obu ścieżkach `ggml_moe_up_gate`/`ggml_moe_up_gate_ext`.

## Wyniki weryfikacji produkcyjnej (25.12, VM 107, Node 1, 14 rdzeni `24–37`, `-np 2`)

- **Szybkość:** prefill **87,9–93,4 tok/s** (+68–78% vs mainline `52,2 tok/s`), decode **17,1–17,8 tok/s** (+39–45% vs `12,3 tok/s`), start **13 s** (vs 35 s), ciepła tura `house-control` **4,8 s** (vs 6,7 s), RAM **32,45 GiB**.
- **Pełna weryfikacja jakości ×3 (8 skilli, 59 przypadków × 3 = 177 przebiegów):** **1139/1140 kontroli (99,9%, 176/177 czystych)** w **11,5 min** — w tym `wingman-hint` **111/111 (100%)**, `message-digest` 186/186, `voice-note` 147/147, `by-the-way` 144/144, `morning-briefing` 153/153, `relative-date` 90/90, `needs-action-today` 42/42, `house-control` 266/267.
- **Dlaczego bez wbudowanego MTP w produkcji:** MTP w `ik_llama.cpp` wymusza `-np 1` (1 slot) i w testach psuło zatrzymanie po `[MORE]` w `house_question_long` (0/3 z MTP vs 3/3 bez MTP); bez MTP Bocian zachowuje 2 równoległe sloty (`-np 2`) i pełną precyzję.
