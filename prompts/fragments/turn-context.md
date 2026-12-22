---
id: turn-context
description: Ostatnia wiadomość użytkownika w rozmowie z modelem — fakty dobrane do pytania, bieżąca sytuacja w domu i pytanie (DESIGN.md pkt 3.3.A, części 4–6 układu promptu).
metadata:
  model: any
  status: draft
  inputs: [facts, speaker, now, presence, house_mode, mode_rules, question]
  design: DESIGN.md pkt 3.3.A (układ promptu, prywatność)
---
Dane do tego pytania:
{{facts}}

Mówi: {{speaker}}. Teraz: {{now}}. W domu: {{presence}}. Tryb domu: {{house_mode}}.
{{mode_rules}}

Pytanie: {{question}}
