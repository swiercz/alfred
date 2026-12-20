# Newton: przygotowanie do utworzenia maszyn Alfreda i HPS-u

> **Na podstawie:** DESIGN.md v2.50 (pkt 1.9, 3.3.A, 3.3.E, 3.3.G, 3.3.L, sekcja 5 — moduł 1, sekcja 6 pkt 10 i 23) oraz stanu Newtona z 20.12 ([cpu-numa.md](cpu-numa.md), rozdz. 6). Liczby oznaczone „szac.” to szacunki.

## 1. Co już jest gotowe (20.12)

| Obszar | Stan |
| :--- | :--- |
| Pamięć | oba węzły mieszczą nowe maszyny (budżet w rozdz. 4); ARC hosta ograniczony do 32 GiB |
| Obecne maszyny | przypięte przejściowo: TrueNAS, OPNsense i ingress na węźle 0, pozostałe na węźle 1. Docelowe pule ustawia się bez restartu, gdy ruszą nowe maszyny ([cpu-numa.md](cpu-numa.md), rozdz. 6) |
| Procesory | Broadwell z AVX2, FMA i F16C (bez AVX-512) — `llama.cpp` i `sherpa-onnx` działają na CPU |
| IOMMU | działa (przekazany kontroler SATA w TrueNAS), więc później można przekazać kartę graficzną |
| Obraz systemu | Debian 13.3 netinst jest w magazynie `local` |

## 2. Do sprawdzenia (skrypt tylko czyta)

```bash
{
echo "### Proxmox"; pveversion
echo "### Wolna pamięć"; numactl -H | grep free
echo "### Wolny numer VM"; pvesh get /cluster/nextid
echo "### Kontenery LXC"; pct list
echo "### Dyski"; lsblk -d -o NAME,SIZE,ROTA,TRAN,MODEL
echo "### Magazyny"; pvesm status
zpool list -o name,size,alloc,free,health
zfs get -H -o name,property,value encryption,keystatus rpool rpool/data 2>/dev/null
echo "### Sieć"; grep -E '^(auto|iface)|bridge-|vlan' /etc/network/interfaces
echo "### Karty graficzne"
for d in $(lspci -D | awk '/VGA|Display|3D/ {print $1}'); do p=/sys/bus/pci/devices/$d; drv=$(readlink $p/driver); grp=$(readlink $p/iommu_group); echo "$d węzeł=$(cat $p/numa_node) sterownik=${drv##*/} grupa_iommu=${grp##*/} | $(lspci -s $d | cut -d' ' -f2-)"; done
echo "### IOMMU"; grep -o 'intel_iommu=[a-z]*\|iommu=[a-z]*' /proc/cmdline; dmesg | grep -m2 -i 'DMAR: IOMMU enabled\|iommu: Default domain'
echo "### Obrazy ISO"; pvesm list local --content iso
echo "### THP"; cat /sys/kernel/mm/transparent_hugepage/enabled
} 2>&1 | tee /tmp/alfred-gotowosc.txt
```

Co wynika z raportu:
- **Numery i kontenery** (`nextid`, `pct list`) — czy numery 107–109 są wolne i czy na Newtonie działają kontenery LXC, które też trzeba przypiąć do puli.
- **Miejsce na dyski nowych maszyn** (`lsblk`, `pvesm status`, `zpool list`) — propozycja w rozdz. 4: razem ok. 500 GB.
- **Szyfrowanie** (`encryption`, `keystatus`) — wymaganie z pkt 1.9 (serwerownia nie jest wyłącznie nasza), otwarta sekcja 6 pkt 10.
- **Mosty sieciowe** — czy `vmbr2` obsługuje VLAN-y i gdzie dodać nowe mosty (rozdz. 3 pkt 3).
- **RX 5500 XT** — przy którym węźle siedzi, czy ma własną grupę IOMMU i jaki ma sterownik (`amdgpu` — używa go host, `vfio-pci` — gotowy do przekazania). Żadna z maszyn 100–106 nie ma go dziś przekazanego. Nie blokuje utworzenia maszyn: kartę dodaje się później (restart jednej maszyny). Karty z serii RX 5000 bywają kłopotliwe przy restarcie maszyny z przekazaną kartą (potrzebny moduł `vendor-reset` albo restart hosta) — do sprawdzenia przy przekazaniu.

## 3. Decyzje przed utworzeniem maszyn

1. **Jedna czy dwie maszyny Alfreda** (DESIGN.md, sekcja 6 pkt 23). Polecam dwie: usługi na węźle 0, modele na węźle 1. Każdą przypina się standardowymi opcjami Proxmoksa, a przyszła karta graficzna trafia do maszyny z modelami.
2. **Szyfrowanie dysków** (sekcja 6 pkt 10). Jeśli `rpool` nie jest szyfrowany, polecam LUKS wewnątrz maszyn (w instalatorze Debiana: zaszyfrowany LVM). Na start hasło wpisuje się w konsoli Proxmoksa po każdym restarcie maszyny, a po postawieniu serwera Tang na QNAP-ie maszyny odblokowują się same przez VPN (Clevis, pkt 3.3.G). Nie wymaga zmian na hoście. Alternatywa: szyfrowany zbiór danych ZFS na hoście jako osobny magazyn Proxmoksa — klucz trzeba załadować po restarcie hosta, zanim ruszą maszyny.
3. **Sieć** (pkt 3.3.E i 3.3.G):
   - `alfred-llm` — tylko wewnętrzny most bez portu fizycznego i bez OPNsense (np. `vmbr9`): maszyna nie ma żadnej drogi do internetu i widzi tylko `alfred`; modele pobiera `alfred` i kopiuje je przez ten most;
   - `alfred` i `hps` potrzebują VPN do mieszkania (Home Assistant i MQTT na QNAP-ie, kamery, czujniki mmWave, węzły audio); `alfred` dodatkowo internetu tylko do adresów z listy `egress_guard`, a `hps` — bez internetu;
   - wariant A: `vmbr2` jak obecne maszyny i reguły OPNsense dla adresów `alfred` i `hps` — najmniej pracy, ale w tej samej sieci są windows-server, docker i webtop;
   - wariant B (polecany): osobny segment dla Alfreda i HPS-u — nowy most (np. `vmbr3`) albo VLAN na `vmbr2`, nowy interfejs w OPNsense z regułami i trasą przez VPN. Biometria z HPS-u i surowe transkrypcje nie są wtedy osiągalne z innych maszyn.

   Pytania: czy VPN site-to-site kończy się na OPNsense (WireGuard czy IPsec)? Które sieci mieszkania są dziś osiągalne z `vmbr2` (Home Assistant na QNAP-ie, VLAN kamer, VLAN IoT)?
4. **Pamięć `alfred-llm`** — 80 GB zamiast wcześniej proponowanych 96 GB (budżet węzła 1 w rozdz. 4).
5. **Kolejność.** HPS to etap 1, a pomiary modeli (`llama-bench`) należą do etapu 0, więc `hps` i `alfred-llm` są potrzebne od razu, a `alfred` — od modułu 2. Polecam utworzyć wszystkie trzy naraz: pule rdzeni i pamięci układa się wtedy jeden raz.

## 4. Proponowane maszyny

| VM (propozycja ID) | vCPU | RAM | Dysk | Sieć | Węzeł i rdzenie |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `alfred` — usługi (107) | 12 | 48 GB | ok. 200 GB, szyfrowany | segment Alfreda (VPN do mieszkania; internet tylko przez `egress_guard`) i `vmbr9` do `alfred-llm` | węzeł 0: 8–13 i 48–53 |
| `alfred-llm` — modele (108) | 14 | 80 GB | ok. 200 GB (modele ok. 100 GB, zapas na kolejne wersje), szyfrowany | tylko `vmbr9` | węzeł 1: 26–39 |
| `hps` (109) | 6 | 32 GB | ok. 100 GB, szyfrowany (biometria) | segment Alfreda (VPN do mieszkania), bez internetu | węzeł 0: 2–7 i 42–47 |

- **Pamięć `alfred-llm`** (szac.): Bocian S w Q4 ok. 22 GB, Qwen3.8-27B w Q8 ok. 29 GB (w Q4–Q5 ok. 17–20 GB), pamięć podręczna KV w tmpfs ok. 10–20 GB i system — razem ok. 65–75 GB, więc 80 GB wystarcza. Więcej — po pomiarach, jeśli zwolni się pamięć na węźle 1.

**Budżet pamięci węzłów** (szac., GiB, najgorszy przypadek):

| Węzeł (ok. 252 GiB) | Obecne maszyny | Nowe maszyny | Host i część ARC | Zapas |
| :--- | :--- | :--- | :--- | :--- |
| 0 | 104 (TrueNAS 80, OPNsense 16, ingress 8) | 80 (`alfred` 48, `hps` 32) | ok. 25 | ok. 40 |
| 1 | 128 (4 × 32) | 80 (`alfred-llm`) | ok. 25 | ok. 20 |

- **Dlaczego najgorszy przypadek:** nowe maszyny mają pamięć przypiętą do węzła (`policy=bind`), więc nie sięgną do drugiego. Gdy węzeł się zapełni, jądro zwalnia pamięć podręczną, a w ostateczności zabija proces (OOM) — także proces całej maszyny. Obecne maszyny z balonem pamięci zwykle używają mniej niż w konfiguracji, ale z czasem mogą zająć całość.
- **Host i ARC:** z odczytów z 20.12 razem ok. 45 GiB (ARC 30,5 GiB i ok. 14 GiB reszty hosta), czyli ok. 20–25 GiB na węzeł.
- **Przy 96 GB** dla `alfred-llm` zapas węzła 1 spada do kilku GiB — za mało. Więcej pamięci dla modeli: po zmniejszeniu pozostałych maszyn na węźle 1 albo z `policy=preferred` (gdy zabraknie miejsca, część pamięci trafi na węzeł 0 — wolniej, ale bez OOM).

**Wspólne ustawienia:**
- `cpu: host`, `machine: q35`, `bios: ovmf` — q35 i OVMF ułatwią późniejsze przekazanie karty graficznej;
- `numa: 1` z wpisem `numa0: cpus=…,hostnodes=…,memory=…,policy=bind` i `affinity` z puli;
- `balloon: 0`, `allow-ksm: 0`, `agent: 1`;
- dyski `virtio-scsi-single` z `iothread=1`.

**Gdy nowe maszyny ruszą,** zawęża się przypięcie obecnych maszyn do docelowych pul (TrueNAS, OPNsense i ingress: 14–19 i 54–59; pozostałe: 20–25 i 60–65) i zmniejsza vCPU debian-kruchy, docker i webtop do najwyżej 12 ([cpu-numa.md](cpu-numa.md), rozdz. 2 i 6).

Polecenia `qm create` dla każdej maszyny — po decyzjach z rozdz. 3 i wyniku skryptu z rozdz. 2.
