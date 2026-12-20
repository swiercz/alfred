# Newton: przygotowanie i utworzenie maszyny Alfreda

> **Na podstawie:** DESIGN.md v2.51 (pkt 1.9, 3.3.A, 3.3.G, 3.3.L, sekcja 5 — moduł 1, sekcja 6 pkt 10, 23 i 24), stanu Newtona z 20.12 ([cpu-numa.md](cpu-numa.md), rozdz. 6) i wyniku skryptu z rozdz. 1. Liczby oznaczone „szac.” to szacunki.

## 1. Wynik sprawdzenia (20.12)

| Obszar | Stan | Wniosek |
| :--- | :--- | :--- |
| Proxmox | VE 9.3.1; działa jądro 7.0.14-8, zainstalowane jest nowsze 7.0.14-26 | nowsze jądro wejdzie przy najbliższym planowym restarcie hosta — nie blokuje |
| Pamięć | wolne: ok. 136 GiB na węźle 0 i ok. 189 GiB na węźle 1; interfejs Proxmoksa pokazuje ok. 170 GB zajęte | zgodne z rachunkiem: maszyny ok. 125 GB (w tym TrueNAS 80 i windows-server 32), ARC ok. 31 GB, reszta hosta ok. 14 GB; budżet węzłów w rozdz. 4 |
| Numery i kontenery | wolny numer 107; na Newtonie nie ma kontenerów LXC | — |
| Dysk | pula ZFS `rpool` na jednym dysku NVMe (Netac 1 TB), bez lustra: 333 GB zajęte, 595 GB wolne; dyski maszyn są cienko przydzielane (zajęte ok. 300 GiB przy 440 GiB dysków) | miejsca wystarczy (rozdz. 3); przy jednym dysku kopie zapasowe maszyny Alfreda są konieczne |
| Kopie maszyn | udział CIFS `newton-backups` (4,6 TB, zajęte 1,3 TB) | do ustalenia, gdzie fizycznie jest — kopia na tym samym serwerze nie chroni przed jego awarią (DESIGN.md pkt 3.3.G) |
| Szyfrowanie | `rpool` i `rpool/data` bez szyfrowania | decyzja: bez szyfrowania (rozdz. 2) |
| Sieć | `vmbr0` (eno1) — zarządzanie hostem, `vmbr1` (ens2f0) — WAN OPNsense, `vmbr2` (eno4) — sieć maszyn za OPNsense; bez VLAN-ów; wolne porty eno2, eno3 i ens2f1 | maszyna Alfreda w `vmbr2`; VPN do mieszkania kończy się na OPNsense |
| Karty graficzne | tylko grafika kontrolera BMC (ASPEED, węzeł 0) | **RX 5500 XT niewidoczny w `lspci`** — do wyjaśnienia (DESIGN.md, sekcja 6 pkt 24) |
| IOMMU | włączone (`Default domain type: Translated`); przekazany kontroler SATA działa | kartę graficzną można przekazać później |
| Obrazy ISO | Debian 13.3 netinst i DVD w `local` | instalacja z netinst |
| THP | tryb `madvise` — QEMU sam oznacza pamięć maszyn do dużych stron | bez zmian |

Skrypt sprawdzający (tylko czyta; wkleić w całości — po jednej linii nawias klamrowy na końcu daje błąd składni):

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

## 2. Decyzje Przemka (20.12)

1. **Jedna maszyna Alfreda** — wszystkie komponenty Alfreda na Newtonie razem, na obu węzłach (DESIGN.md, sekcja 6 pkt 23). Gość widzi dwa węzły NUMA. Pamięć przypinają wpisy `numa0` i `numa1`, a każdy vCPU osobno — skrypt Proxmoksa (*hookscript*), bo `affinity` przypina tylko cały proces maszyny.
2. **Bez szyfrowania** (sekcja 6 pkt 10). Dane są na osobnym dysku wirtualnym, więc szyfrowanie (LUKS) można dodać później bez ponownej instalacji: nowy zaszyfrowany dysk, kopia danych, podmiana.
3. **VPN do mieszkania kończy się na OPNsense** — maszyna Alfreda jest w `vmbr2`, jak pozostałe. Zapora OPNsense dla jej adresu (stałe przypisanie w DHCP albo adres statyczny): sieci mieszkania przez VPN; internet bez ograniczeń tylko na czas instalacji, potem wyłącznie adresy z listy `egress_guard` — zanim do maszyny trafią dane z mieszkania.
4. **HPS** — osobna maszyna (DESIGN-hps.md, rozdz. 8), na razie też bez szyfrowania; do potwierdzenia, polecenia w rozdz. 5.

## 3. Maszyna Alfreda (VM 107 `alfred`)

| Część | vCPU gościa | Rdzenie hosta | Pamięć | Zadania |
| :--- | :--- | :--- | :--- | :--- |
| węzeł gościa 0 | 0–13 | 7–13 i 47–53 (węzeł 0) | 48 GB z węzła 0 | usługi: rozpoznawanie mowy, bramka audio, orkiestrator, router Gemini, `egress_guard`, Redis, PostgreSQL, Piper |
| węzeł gościa 1 | 14–27 | 26–39 (węzeł 1, bez drugich wątków) | 80 GB z węzła 1 | `llama.cpp`: model ciągły, nocą model nocny |
| pozostałe wątki QEMU | — | 0–1 i 40–41 (pula hosta) | — | wejście-wyjście dysków i sieci |

- **2 gniazda po 14 rdzeni** — gniazda gościa pokrywają się z jego węzłami NUMA. Przy jednym gnieździe jądro gościa ostrzega, że rdzenie ze wspólną pamięcią L3 leżą na dwóch węzłach.
- Dlatego część usług ma 14 vCPU: pula 7–13 jest o jeden rdzeń większa niż wcześniej, a pula HPS-u maleje do 2–6 (10 wątków na 6 vCPU).
- **Dyski:** `scsi0` 64 GB — system; `scsi1` 200 GB — dane w `/srv` (modele ok. 100 GB, PostgreSQL, obrazy kontenerów). Oba cienko przydzielane, z `discard=on`. Razem z HPS-em (64 GB) przydział rośnie o ok. 330 GB; faktycznie zajęte na start szac. ok. 150 GB, czyli ok. 50–55% puli.

### 3.1. Polecenia (host Newton)

1. Magazyn `local` musi przyjmować skrypty (*snippets*) — polecenie dopisuje je do obecnej listy:
   ```bash
   c=$(awk '$1 ~ /:$/ {f=($1=="dir:" && $2=="local")} f && $1=="content" {print $2}' /etc/pve/storage.cfg); echo "local: $c"
   case ",$c," in *,snippets,*) ;; *) [ -n "$c" ] && pvesm set local --content "$c,snippets" ;; esac
   ```
2. Skrypt przypinający wątki:
   ```bash
   mkdir -p /var/lib/vz/snippets
   cat > /var/lib/vz/snippets/alfred-pin.sh <<'EOF'
   #!/bin/bash
   # Hookscript Proxmoksa dla VM Alfreda: przypina każdy wątek QEMU osobno.
   # vCPU 0-13  (węzeł gościa 0, usługi) -> host 7-13 i 47-53 (węzeł 0)
   # vCPU 14-27 (węzeł gościa 1, modele) -> host 26-39 (węzeł 1)
   # pozostałe wątki (pętla główna, iothread, vhost) -> host 0-1 i 40-41
   [ "$2" = post-start ] || exit 0
   MAP=(7 8 9 10 11 12 13 47 48 49 50 51 52 53 26 27 28 29 30 31 32 33 34 35 36 37 38 39)
   pid=$(cat /var/run/qemu-server/$1.pid) || exit 0
   for t in /proc/$pid/task/*; do
     if [[ $(cat $t/comm 2>/dev/null) =~ ^CPU\ ([0-9]+)/KVM$ ]]; then c=${MAP[${BASH_REMATCH[1]}]}; else c=0-1,40-41; fi
     taskset -pc $c ${t##*/} >/dev/null 2>&1
   done
   logger -t alfred-pin "VM $1: wątki przypięte"
   exit 0
   EOF
   chmod +x /var/lib/vz/snippets/alfred-pin.sh
   ```
3. Utworzenie maszyny:
   ```bash
   qm create 107 --name alfred --ostype l26 \
     --machine q35 --bios ovmf --efidisk0 local-zfs:1,efitype=4m,pre-enrolled-keys=0 \
     --cpu host --sockets 2 --cores 14 --numa 1 \
     --numa0 cpus=0-13,hostnodes=0,memory=49152,policy=bind \
     --numa1 cpus=14-27,hostnodes=1,memory=81920,policy=bind \
     --memory 131072 --balloon 0 --allow-ksm 0 \
     --affinity 7-13,26-39,47-53 --hookscript local:snippets/alfred-pin.sh \
     --scsihw virtio-scsi-single \
     --scsi0 local-zfs:64,iothread=1,discard=on,ssd=1 \
     --scsi1 local-zfs:200,iothread=1,discard=on,ssd=1 \
     --net0 virtio,bridge=vmbr2 \
     --ide2 local:iso/debian-13.3.0-amd64-netinst.iso,media=cdrom --boot 'order=scsi0;ide2' \
     --agent 1 --onboot 1 --startup order=4,up=60
   ```
4. Zawężenie obecnych maszyn — od razu, bez restartu. `qm set` zapisuje przypięcie na stałe (Proxmox pokaże je jako zmianę oczekującą do restartu). Rdzenie HPS-u (2–6 i 42–46) zostają przejściowo dla TrueNAS, OPNsense i ingress:
   ```bash
   for i in 100 101 104; do taskset -a -cp 2-6,14-19,42-46,54-59 $(cat /var/run/qemu-server/$i.pid) >/dev/null && qm set $i --affinity 2-6,14-19,42-46,54-59; done
   for i in 102 103 105 106; do taskset -a -cp 20-25,60-65 $(cat /var/run/qemu-server/$i.pid) >/dev/null && qm set $i --affinity 20-25,60-65; done
   for i in $(seq 100 106); do echo "== $i:$(taskset -cp $(cat /var/run/qemu-server/$i.pid) | cut -d: -f2)"; done
   ```
5. Start i sprawdzenie przypięcia:
   ```bash
   qm start 107
   p=$(cat /var/run/qemu-server/107.pid)
   for t in /proc/$p/task/*; do echo "$(cat $t/comm) -> $(taskset -cp ${t##*/} | cut -d: -f2)"; done | sort -V
   numastat -p $p | tail -1
   journalctl -t alfred-pin -n 2
   ```
   Oczekiwane: `CPU 0/KVM`–`CPU 6/KVM` → 7–13, `CPU 7/KVM`–`CPU 13/KVM` → 47–53, `CPU 14/KVM`–`CPU 27/KVM` → 26–39, pozostałe wątki → 0, 1, 40, 41. Pamięć rośnie na obu węzłach, najwyżej do 48 i 80 GB.
6. Opcjonalnie, przy dogodnym restarcie: debian-kruchy, docker i webtop do 12 vCPU, bo pula węzła 1 ma 12 wątków:
   ```bash
   for i in 103 105 106; do qm set $i --cores 12 && qm reboot $i --timeout 300; done
   ```

### 3.2. Instalacja i ustawienia w gościu

- Debian 13 z netinst przez konsolę Proxmoksa: tylko „SSH server” i „standard system utilities”; `scsi0` — system bez swapu (DESIGN.md pkt 3.3.A), `scsi1` — ext4 w `/srv`.
- Po instalacji: `apt install qemu-guest-agent numactl` i `numactl -H` — dwa węzły po 14 CPU, ok. 48 i 80 GB.
- Usługi przypięte do węzła gościa 0 (systemd: `CPUAffinity=0-13`, `NUMAPolicy=bind`, `NUMAMask=0`); `llama.cpp` na węźle 1: `numactl --cpunodebind=1 --membind=1`, `--threads 14`, `--mlock` (w usłudze `LimitMEMLOCK=infinity`).
- vCPU k i k+7 (k = 0–6) to dwa wątki tego samego rdzenia hosta — rdzenie zarezerwowane dla poleceń wybierać parami (np. vCPU 0 i 7).
- Kopie zapasowe: maszyna w zadaniu kopii Proxmoksa, a bazy osobno na QNAP-ie (DESIGN.md pkt 3.3.G).

## 4. Budżet pamięci węzłów

Szacunek w GiB, najgorszy przypadek:

| Węzeł (ok. 252 GiB) | Obecne maszyny | Nowe maszyny | Host i część ARC | Zapas |
| :--- | :--- | :--- | :--- | :--- |
| 0 | 104 (TrueNAS 80, OPNsense 16, ingress 8) | 80 (Alfred — usługi 48, HPS 32) | ok. 25 | ok. 40 |
| 1 | 128 (4 × 32) | 80 (Alfred — modele) | ok. 25 | ok. 20 |

- **Dziś pamięci jest dużo** (Proxmox: ok. 170 GB zajęte z ok. 504 GiB), bo debian-kruchy, docker i webtop używają po 1–3 GB z 32 GB. Budżet liczy jednak najgorszy przypadek każdego węzła osobno: z czasem te maszyny mogą zająć całą przydzieloną pamięć, a pamięć Alfreda jest przypięta (`policy=bind`) i nie sięgnie do drugiego węzła. Gdy węzeł się zapełni, jądro zwalnia pamięć podręczną, a w ostateczności zabija proces (OOM) — także proces całej maszyny.
- **Część modeli** (szac.): Bocian S w Q4 ok. 22 GB, Qwen3.8-27B w Q8 ok. 29 GB (w Q4–Q5 ok. 17–20 GB), pamięć podręczna KV w tmpfs ok. 10–20 GB i system — razem ok. 65–75 GB, więc 80 GB wystarcza.
- **Przy 96 GB** zapas węzła 1 spadłby do kilku GiB. Jeśli modele będą potrzebowały więcej: `numa1` z `policy=preferred` (gdy zabraknie miejsca, część pamięci trafi na węzeł 0 — wolniej, ale bez OOM) albo mniej pamięci w pozostałych maszynach węzła 1.
- **Host i ARC:** z odczytów z 20.12 razem ok. 45 GiB (ARC 30,5 GiB i ok. 14 GiB reszty hosta), czyli ok. 20–25 GiB na węzeł.

## 5. Maszyna HPS-u (VM 108 `hps`, po potwierdzeniu)

6 vCPU, 32 GB z węzła 0, rdzenie 2–6 i 42–46, dysk 64 GB, `vmbr2` bez internetu (zapora OPNsense; internet tylko na czas instalacji), na razie bez szyfrowania. Jedno gniazdo i jeden węzeł, więc wystarczy `affinity` — bez skryptu.

```bash
qm create 108 --name hps --ostype l26 \
  --machine q35 --bios ovmf --efidisk0 local-zfs:1,efitype=4m,pre-enrolled-keys=0 \
  --cpu host --sockets 1 --cores 6 --numa 1 --numa0 cpus=0-5,hostnodes=0,memory=32768,policy=bind \
  --memory 32768 --balloon 0 --allow-ksm 0 --affinity 2-6,42-46 \
  --scsihw virtio-scsi-single --scsi0 local-zfs:64,iothread=1,discard=on,ssd=1 \
  --net0 virtio,bridge=vmbr2 \
  --ide2 local:iso/debian-13.3.0-amd64-netinst.iso,media=cdrom --boot 'order=scsi0;ide2' \
  --agent 1 --onboot 1 --startup order=4,up=30
```

Po jej starcie TrueNAS, OPNsense i ingress przechodzą do docelowej puli 14–19 i 54–59 (tak samo jak w rozdz. 3.1, krok 4: `taskset -a -cp` i `qm set --affinity`).
