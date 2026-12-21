# Newton: przygotowanie i utworzenie maszyny Alfreda (z HPS-em)

> **Na podstawie:** DESIGN.md v2.52 (pkt 1.8, 1.9, 3.3.A, 3.3.G, 3.3.L, sekcja 5 — moduł 1, sekcja 6 pkt 10, 23 i 24), stanu Newtona z 20.12 ([cpu-numa.md](cpu-numa.md), rozdz. 6) i wyniku skryptu z rozdz. 1. Liczby oznaczone „szac.” to szacunki. Rozdz. 3.2 zaktualizowany do DESIGN.md v2.73 (kontenery Docker Compose zamiast grup usług systemd).

## 1. Wynik sprawdzenia (20.12)

| Obszar | Stan | Wniosek |
| :--- | :--- | :--- |
| Proxmox | VE 9.3.1; działa jądro 7.0.14-8, zainstalowane jest nowsze 7.0.14-26 | nowsze jądro wejdzie przy najbliższym planowym restarcie hosta — nie blokuje |
| Pamięć | wolne: ok. 136 GiB na węźle 0 i ok. 189 GiB na węźle 1; interfejs Proxmoksa pokazuje ok. 170 GB zajęte. `numastat -c qemu` (17:50): na węźle 0 maszyny zajmują 95,9 GB (TrueNAS 82, OPNsense 10,9, ingress 3), na węźle 1 — 40,1 GB (windows-server 32,8, pozostałe ok. 7) | wszystkie maszyny na właściwych węzłach; zgodne z rachunkiem: maszyny ok. 125–136 GB, ARC ok. 31 GB, reszta hosta ok. 14 GB; budżet węzłów w rozdz. 4 |
| Numery i kontenery | wolny numer 107; na Newtonie nie ma kontenerów LXC | — |
| Dysk | pula ZFS `rpool` na jednym dysku NVMe (Netac 1 TB), bez lustra: 333 GB zajęte, 595 GB wolne; dyski maszyn są cienko przydzielane (`sparse 1`; zajęte ok. 300 GiB przy 440 GiB dysków) | miejsca wystarczy (rozdz. 3); jeden dysk bez lustra, ale cała pula ma kopię na TrueNAS — awaria NVMe oznacza odtworzenie, a nie utratę danych. 20.12 pobranie ok. 75 GB modeli nasyciło ten dysk na ok. 25 minut (IO delay hosta do ok. 20%, nacisk IO ok. 100%, load average ok. 65). Pomiar w trakcie: zapis tylko ok. 33 MB/s przy ok. 300 operacjach/s, 75–83 ms na zapis, zapisy synchroniczne czekały w kolejce do 51 s; dysk ma 43°C (bez przegrzewania), zużycie 49% i 73,6 TB zapisanych — typowe dla taniego dysku domowego po zapełnieniu szybkiej pamięci podręcznej. Duże zapisy z VM 107 trzeba wygładzać (rozdz. 3.2); propozycja wymiany — DESIGN.md, sekcja 6 pkt 25 |
| Kopie maszyn | udział CIFS `newton-backups` na VM TrueNAS (`172.23.0.2`, udział `proxmox-backups-newton`, konto `proxmox`; 4,6 TB, zajęte 1,3 TB) z retencją magazynu `keep-all=1` — kopie nie są usuwane; jedyne zadanie kopii: co tydzień (niedziela 01:00), maszyny 100–102, 30 ostatnich kopii; cała pula `rpool` ma też kopię na TrueNAS | TrueNAS jest na tym samym serwerze, więc bazy Alfreda i HPS-u idą dodatkowo na QNAP (DESIGN.md pkt 3.3.G); kopie VM 107 zawierają biometrię oraz L2 i L3 — udział tylko dla konta `proxmox`. VM 107 nie jest w żadnym zadaniu, więc dostaje osobne: co tydzień, 4 ostatnie kopie, czyli najwyżej ok. 28 dni (rozdz. 3.2) |
| Szyfrowanie | `rpool` i `rpool/data` bez szyfrowania | decyzja: bez szyfrowania (rozdz. 2) |
| Sieć | `vmbr0` (eno1) — zarządzanie hostem, `vmbr1` (ens2f0) — WAN OPNsense, `vmbr2` (eno4) — sieć maszyn za OPNsense (172.23.0.0/16; TrueNAS 172.23.0.2); bez VLAN-ów; wolne porty eno2, eno3 i ens2f1 | maszyna Alfreda w `vmbr2`; VPN do mieszkania kończy się na OPNsense |
| Karty graficzne | tylko grafika kontrolera BMC (ASPEED, węzeł 0) | **Newton nie ma dziś karty graficznej** (potwierdzone przez Przemka) — wszystko na CPU |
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

1. **Jedna maszyna na wszystko** — usługi Alfreda, modele i HPS (DESIGN.md, sekcja 6 pkt 23). HPS zostaje osobnym systemem, ale w tej samej maszynie: własne usługi, rdzenie, pamięć, baza i zapora (rozdz. 3.2). Porównanie z kilkoma maszynami — rozdz. 5.
2. **Bez szyfrowania** (sekcja 6 pkt 10). Szyfrowanie (LUKS) można dodać później bez ponownej instalacji: nowy, zaszyfrowany dysk wirtualny, przeniesienie danych z `/srv`, podmiana.
3. **VPN do mieszkania kończy się na OPNsense** — maszyna jest w `vmbr2`, jak pozostałe. Zapora OPNsense dla jej adresu (stałe przypisanie w DHCP albo adres statyczny): sieci mieszkania przez VPN; internet bez ograniczeń tylko na czas instalacji, potem wyłącznie adresy z listy `egress_guard` — zanim do maszyny trafią dane z mieszkania.
4. **Bez karty graficznej** — Newton nie ma dziś żadnej (sekcja 6 pkt 24); rozpoznawanie mowy, osadzenia, reranker i modele językowe działają na CPU.

## 3. Maszyna (VM 107 `alfred`)

| Część | vCPU gościa | Rdzenie hosta | Pamięć | Zadania |
| :--- | :--- | :--- | :--- | :--- |
| HPS (węzeł gościa 0) | 0–9 | 2–6 i 42–46 (węzeł 0) | część 80 GB z węzła 0 (szac. 16–32 GB) | śledzenie, tożsamość, biometria, klasa obecności, alerty |
| usługi Alfreda (węzeł gościa 0) | 10–23 | 7–13 i 47–53 (węzeł 0) | reszta 80 GB z węzła 0 | rozpoznawanie mowy, bramka audio, orkiestrator, router Gemini, `egress_guard`, osadzenia i reranker, Redis, PostgreSQL, Piper |
| modele (węzeł gościa 1) | 24–37 | 26–39 (węzeł 1) | 80 GB z węzła 1 | `llama.cpp`: model ciągły, nocą model nocny |
| zapasowe (węzeł gościa 1) | 38–47 | 66–75 (drugie wątki rdzeni modeli) | — | domyślnie nieużywane; np. pomiar skalowania `llama.cpp` |
| pozostałe wątki QEMU | — | 0–1 i 40–41 (pula hosta) | — | wejście-wyjście dysków i sieci |

- **2 gniazda po 24 vCPU** — gniazda gościa pokrywają się z jego węzłami NUMA. Przy jednym gnieździe jądro gościa na procesorze Broadwell zgłasza przy starcie ostrzeżenie o wspólnej pamięci L3 na dwóch węzłach. Oba gniazda muszą mieć tyle samo vCPU, stąd 10 zapasowych na węźle 1.
- **Dysk:** jeden, `scsi0` 256 GB na NVMe (cienko przydzielany, z `discard=on`): system, aktywne modele (ok. 60 GB), bazy Alfreda i HPS-u, obrazy kontenerów — faktycznie zajęte na start szac. ok. 120–150 GB; przydział puli rośnie o 256 GB (razem ok. 75% puli). Dane Alfreda w `/srv`, dane HPS-u w `/srv/hps` (osobny użytkownik); zapełnienie dysku wychwyci samokontrola (F17). Duże, rzadko używane dane — na TrueNAS przez NFS (rozdz. 3.2). Dysku maszyny nie ma sensu trzymać na TrueNAS: dyski HDD w RAIDZ1 mają opóźnienia rzędu milisekund (bazy, system), a Alfred i HPS zależeliby od działania innej maszyny; kopię całego `rpool` TrueNAS i tak już ma.

### 3.1. Polecenia (host Newton)

0. Kopia obecnych konfiguracji maszyn (na wypadek pomyłki): `mkdir -p /root/alfred-backup && cp /etc/pve/qemu-server/10[0-6].conf /root/alfred-backup/`.
1. **Na Newtonie `local` ma już typ `snippets` (`storage.cfg`, 20.12) — ten krok można pominąć.** Magazyn `local` musi przyjmować skrypty (*snippets*) — tylko z takiego magazynu Proxmox uruchamia skrypty maszyn. `pvesm set --content` zastępuje całą listę typów, więc polecenie najpierw odczytuje obecną listę z `/etc/pve/storage.cfg` (np. `iso,vztmpl,backup`), dopisuje `snippets` i zapisuje; jeśli `snippets` już jest, nic nie zmienia. To samo w interfejsie: Datacenter → Storage → `local` → Edit → Content → zaznaczyć dodatkowo *Snippets*:
   ```bash
   c=$(awk '$1 ~ /:$/ {f=($1=="dir:" && $2=="local")} f && $1=="content" {print $2}' /etc/pve/storage.cfg); echo "local: $c"
   case ",$c," in *,snippets,*) ;; *) [ -n "$c" ] && pvesm set local --content "$c,snippets" ;; esac
   ```
2. Skrypt przypinający wątki. **Po co:** `affinity` w Proxmoksie ogranicza całą maszynę do listy rdzeni, ale nie decyduje, który vCPU działa na którym rdzeniu. Maszyna leży na obu procesorach, a pamięć każdej części jest przypięta do jednego węzła. Bez skryptu wątek modelu (pamięć na węźle 1) mógłby trafić na rdzeń węzła 0 i czytać wagi przez łącze między procesorami — szac. 20–35 GB/s zamiast ok. 65 GB/s, czyli model nawet ok. 2 razy wolniejszy. Skrypt uruchamia się sam przy każdym starcie maszyny i przypina każdy vCPU do jednego rdzenia; Proxmox nie ma takiej opcji wbudowanej. Przy dwóch maszynach (każda na jednym węźle) nie byłby potrzebny:
   ```bash
   mkdir -p /var/lib/vz/snippets
   cat > /var/lib/vz/snippets/alfred-pin.sh <<'EOF'
   #!/bin/bash
   # Hookscript Proxmoksa dla VM 107: przypina każdy wątek QEMU osobno.
   # vCPU 0-9   (HPS)      -> host 2-6 i 42-46 (węzeł 0)
   # vCPU 10-23 (usługi)   -> host 7-13 i 47-53 (węzeł 0)
   # vCPU 24-37 (modele)   -> host 26-39 (węzeł 1)
   # vCPU 38-47 (zapasowe) -> host 66-75 (drugie wątki rdzeni modeli, węzeł 1)
   # pozostałe wątki (pętla główna, iothread, vhost) -> host 0-1 i 40-41
   [ "$2" = post-start ] || exit 0
   MAP=(2 3 4 5 6 42 43 44 45 46 7 8 9 10 11 12 13 47 48 49 50 51 52 53 26 27 28 29 30 31 32 33 34 35 36 37 38 39 66 67 68 69 70 71 72 73 74 75)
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
     --cpu host --sockets 2 --cores 24 --numa 1 \
     --numa0 cpus=0-23,hostnodes=0,memory=81920,policy=bind \
     --numa1 cpus=24-47,hostnodes=1,memory=81920,policy=bind \
     --memory 163840 --balloon 0 --allow-ksm 0 \
     --affinity 2-13,26-39,42-53,66-75 --hookscript local:snippets/alfred-pin.sh \
     --scsihw virtio-scsi-single \
     --scsi0 local-zfs:256,iothread=1,discard=on,ssd=1 \
     --net0 virtio,bridge=vmbr2 \
     --ide2 local:iso/debian-13.3.0-amd64-netinst.iso,media=cdrom --boot 'order=scsi0;ide2' \
     --agent 1 --onboot 1 --startup order=4,up=60
   ```
4. Obecne maszyny do docelowych pul — od razu, bez restartu. **Po co:** `affinity` mówi, gdzie maszyna może działać, ale nie zabrania tych rdzeni innym. Dziś pozostałe maszyny mogą działać na całym swoim węźle (przejściowe przypięcie z 20.12, „do czasu nowych maszyn”), więc np. webtop (16 vCPU) może zajmować rdzenie 26–39, na których będą liczone modele, a TrueNAS przy scrubie — rdzenie HPS-u i rozpoznawania mowy. Krok można odłożyć (VM 107 działa i bez niego), ale wtedy szybkość Alfreda i wyniki pomiarów zależą od obciążenia innych maszyn. `qm set` zapisuje przypięcie na stałe (Proxmox pokaże je jako zmianę oczekującą do restartu):
   ```bash
   for i in 100 101 104; do taskset -a -cp 14-19,54-59 $(cat /var/run/qemu-server/$i.pid) >/dev/null && qm set $i --affinity 14-19,54-59; done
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
   Oczekiwane: `CPU 0–4/KVM` → 2–6, `CPU 5–9/KVM` → 42–46, `CPU 10–16/KVM` → 7–13, `CPU 17–23/KVM` → 47–53, `CPU 24–37/KVM` → 26–39, `CPU 38–47/KVM` → 66–75, pozostałe wątki → 0, 1, 40, 41. Pamięć rośnie na obu węzłach, najwyżej do 80 GB na każdym.

   **Wynik (20.12, 20:05):** kroki 4 i 5 wykonane. Maszyny 100, 101 i 104 działają na rdzeniach 14–19 i 54–59, a 102, 103, 105 i 106 — na 20–25 i 60–65. Wszystkie 48 vCPU VM 107 przypięte dokładnie według mapy, pozostałe wątki QEMU (m.in. `vhost`, `iou-wrk`, `kvm-nx-lpage-re`) — na 0, 1, 40 i 41; w dzienniku „VM 107: wątki przypięte”. Pamięć tuż po starcie: ok. 100 MB na węźle 0 i 15 MB na węźle 1 — rośnie w miarę używania.
6. webtop z 24 do 16 vCPU (decyzja z 20.12; **zrobione 20.12 o 19:38**, sprawdzone: `cpus: 16`) — w dogodnym momencie, bo restart przerywa sesje pulpitu. Pula węzła 1 ma 12 wątków, więc webtop i tak dostanie najwyżej ich moc; 16 vCPU wystarczy przy zwykłym obciążeniu:
   ```bash
   qm set 106 --cores 16 && qm reboot 106 --timeout 300
   qm config 106 | grep -E '^(cores|affinity)'
   ```
   debian-kruchy i docker (po 16 vCPU) można opcjonalnie zmniejszyć tak samo. Jeśli `qm reboot` zgłosi, że agent QEMU nie działa (webtop ma `agent: 1`, a w gościu nie działa usługa `qemu-guest-agent`), sprawdzić, czy restart nastąpił: `qm pending 106` (zamiast `new cores` powinno być `cur cores: 16`) i `uptime` w `qm status 106 --verbose`. `qm config` pokazuje konfigurację z oczekującymi zmianami, więc tego nie rozstrzyga. TrueNAS, OPNsense i ingress (razem 28 vCPU) dzielą pulę 12 wątków. Jeśli przy dużym ruchu VPN zabraknie mocy, warto zmniejszyć OPNsense do 4–6 vCPU (jej restart przerywa sieć wszystkich maszyn).

### 3.2. Instalacja i podział w gościu

- **Instalacja** (konsola Proxmoksa, Debian 13 netinst; maszyna potrzebuje na ten czas internetu):
  - nazwa hosta `alfred`, sieć z DHCP (OPNsense), strefa czasowa Polska;
  - partycjonowanie ręczne, bez swapu (DESIGN.md pkt 3.3.A — swap zapisałby zawartość pamięci, m.in. L1, na dysk, a z nim do kopii). Partycjonowanie z przewodnikiem proponuje swap (ok. 14 GB) — wtedy w podglądzie partycji usunąć partycję swap i partycję `/`, a w zwolnionym miejscu utworzyć jedną partycję ext4 jako `/`. Docelowo dysk 274,9 GB (`sda`, 256 GiB): nowa tablica partycji, partycja 1 GB jako *EFI System Partition* i reszta ext4 jako `/`. Ostrzeżenie o braku swapu — kontynuować;
  - oprogramowanie: tylko „SSH server” i „standard system utilities”.
- **Po instalacji** w gościu: `apt install qemu-guest-agent numactl nftables` i `systemctl start qemu-guest-agent`; `numactl -H` — dwa węzły po 24 CPU i ok. 80 GB; `lsblk` — `sda` z `/boot/efi` i `/`. Na hoście: `qm set 107 --ide2 none,media=cdrom` (odłączenie obrazu instalatora) i `qm guest cmd 107 ping` (brak komunikatu oznacza, że agent działa).
- **Wynik instalacji (20.12, 20:30):** Debian 13; `numactl -H` — węzeł 0: CPU 0–23 i 80 501 MB, węzeł 1: CPU 24–47 i 80 592 MB, odległości 10/20; dysk: partycja EFI 976 MB i `/` 255 GB, bez swapu; adres z DHCP 172.23.0.7/16 (karta `ens18`). Agent QEMU działa (`qm guest cmd 107 ping` bez błędu), obraz instalatora odłączony, MAC `BC:24:11:B5:91:D2`. Zostaje: stały adres w OPNsense i zadanie kopii.
- **OPNsense:** stałe przypisanie adresu dla MAC maszyny (`qm config 107 | grep net0`), żeby reguły zapory mogły wskazywać jej adres.
- **Trzy części w kontenerach Docker Compose** (decyzja z 20.12 — zamiast grup usług systemd; pliki i instrukcja: [deploy/alfred-vm](../deploy/alfred-vm/README.md)). Docker z oficjalnego repozytorium instaluje skrypt [setup-host.sh](../deploy/alfred-vm/setup-host.sh) — razem z buforem zapisu (niżej), sieciami Dockera w 10.217.0.0/16 (domyślne 172.17–31.x mogłyby się pokryć z siecią maszyn albo sieciami mieszkania) i dziennikami z limitem:

| Część | vCPU gościa (`cpuset`) | Pamięć | Sieć |
| :--- | :--- | :--- | :--- |
| HPS | 0–9 | węzeł 0 — kontener działa na rdzeniach węzła 0, więc jądro daje mu pamięć tego węzła, a gdy jej zabraknie — z węzła 1 (wolniej, ale bez OOM); ochrona przed odbieraniem pamięci (`mem_reservation`), `oom_score_adj: -900` | własna sieć Dockera: sieci mieszkania przez VPN, bez internetu (reguły w łańcuchu `DOCKER-USER`) |
| usługi Alfreda | 10–23 | węzeł 0 (jak HPS), z limitem (`mem_limit`) | sieci mieszkania; do internetu tylko `egress_guard` — jedyny kontener w sieci z wyjściem, z listą dozwolonych adresów; czat w przeglądarce (`webui`, porty 8443–8444) |
| modele | 24–37 | węzeł 1: `numactl --membind=1` w kontenerze (wymaga `cap_add: SYS_NICE` — bez niej filtr seccomp Dockera blokuje `set_mempolicy`), wagi i osadzenia w pamięci procesu (`--load-mode none --lazy-mode off` — w tej wersji `llama.cpp` nie ma `--mlock`; maszyna nie ma swapu, więc pamięć procesu i tak nie trafi na dysk, a próba blokowania kończyła się `failed to mlock`), więc trafiają na węzeł 1 bez czyszczenia pamięci podręcznej plików, a przy generowaniu model nie czyta z dysku | sieć wewnętrzna `models` (`internal: true`): bez internetu i bez portów na zewnątrz; łączą się z nimi tylko usługi Alfreda i `webui` |

- vCPU 38–47 poza domyślnym przydziałem (`CPUAffinity=0-37` w `/etc/systemd/system.conf`) — używane tylko celowo; każdy kontener ma jawny `cpuset`.
- Kontenery bez uprawnień: `cap_drop: ALL` (modele dostają tylko `SYS_NICE`), `no-new-privileges`, system plików tylko do odczytu, użytkownik bez uprawnień, modele zamontowane tylko do odczytu.
- **Zapora w gościu:** sieci Dockera zamiast reguł dla grup systemd. Docker sam zarządza swoimi regułami (iptables-nft) — własne reguły tylko w łańcuchu `DOCKER-USER`, bez `flush ruleset` w `/etc/nftables.conf` (usunąłby reguły Dockera i odciął kontenery). OPNsense widzi jeden adres, więc rozróżnianie usług musi być w maszynie.
- **Dane:** osobne bazy i role PostgreSQL dla HPS-u (rejestr i biometria) i Alfreda; katalog `/srv/hps` montowany tylko w kontenerach HPS-u. Modele tylko do odczytu, z sumami kontrolnymi z oficjalnych repozytoriów.
- **TrueNAS (NFS):** duże, rzadko używane dane — archiwum modeli (wersje nieużywane), nagrania do porównań rozpoznawania mowy, eksporty i archiwa — na udziale NFS z TrueNAS zamontowanym w gościu (np. `/mnt/truenas`, opcje `nofail,_netdev`, żeby brak TrueNAS nie blokował startu). Eksport tylko dla adresu VM 107. Bez baz, biometrii i aktywnych modeli.
- **Duże zapisy** (pobieranie modeli, odtwarzanie kopii) nasycają jedyny dysk NVMe wspólny dla wszystkich maszyn. W gościu mniejszy bufor zapisu, żeby dane szły na dysk równomiernie, a nie dziesiątkami GB naraz: `vm.dirty_background_bytes=268435456` i `vm.dirty_bytes=1073741824` (plik w `/etc/sysctl.d/`, zapisuje go `setup-host.sh`). W razie potrzeby limit zapisu dysku VM 107 w Proxmoksie (`mbps_wr`, zmieniany bez restartu). Do sprawdzenia temperatura dysku pod długim zapisem (`smartctl`) — NVMe w przejściówce bez radiatora może się przegrzewać i zwalniać.
- **Zacinanie Newtona przy testach modeli (21.12):** każdy start modelu czytał cały plik z dysku (Bocian 18 GB; w jednej serii testów ok. 65 GB odczytu w seriach po kilkanaście sekund), a przepakowania i kwantyzacje zapisywały po kilka–kilkanaście GB. Szac. przyczyna: nasycony wspólny NVMe (zapis długotrwale ok. 33 MB/s, zapisy synchroniczne innych maszyn czekały wcześniej do 51 s). Zmiany: `bench/llm/serve.sh` czyta plik z dysku tylko wtedy, gdy wagi w pamięci podręcznej maszyny leżą na złym węźle (zwykle tylko pierwszy raz po pobraniu albo kwantyzacji); na hoście limit dysku VM 107 (`mbps_rd=400`, `mbps_wr=20`; zapis musi być poniżej ok. 33 MB/s, które dysk utrzymuje przy długim zapisie, więc 50 MB/s to za dużo) i `primarycache=metadata` dla jej zvol — gość ma własną pamięć podręczną (160 GB), więc ARC hosta nie musi dublować jej odczytów i nie wypycha danych pozostałych maszyn. Przy następnym zacięciu sprawdzić na hoście nacisk na dysk i pamięć (`/proc/pressure/io`, `/proc/pressure/memory`) oraz `zpool iostat -l rpool 5`; po zacięciu: `zpool status -s -t rpool` (operacje dysku dłuższe niż 30 s, stan TRIM), dziennik jądra (`nvme`, `blocked for more than`) i dziennik `pvestatd` (`status update time` — luki w wykresach Proxmoksa). Docelowo wymiana dysku (DESIGN.md, sekcja 6 pkt 25).
- **Zacięcie 21.12, ok. 14:55–15:12** (wykresy Proxmoksa: nacisk IO „Full” prawie równy „Some”, luki w statystykach, procesor bezczynny): przepakowanie Bociana zapisało 22 GB w 432 s, czyli z prędkością limitu 50 MB/s, której dysk nie utrzymał; potem stary `serve.sh` czytał nowy plik modelu (22 GB) przez ok. 15 min, czyli ok. 25 MB/s — po długim zapisie dysk przez kilkanaście minut także czyta bardzo wolno. Odczyt prosto z dysku (`dd`, bloki 1 MB, 15:28): 258 MB/s, a sprawny NVMe daje szac. ponad 1 GB/s. Do wyjaśnienia: łącze PCIe (przejściówka, gniazdo), praca dysku po zapisie albo zużycie — SMART, stan łącza i powtórny pomiar przy spokojnym hoście.
- **SMART dysku (21.12, 15:30):** stan PASSED, `Critical Warning` 0x00, zapas komórek 100%, pusty dziennik błędów, dwa krótkie autotesty bez błędów, 41°C (nigdy powyżej progu). Niepokojące: 1 nienaprawiony błąd integralności danych (`Media and Data Integrity Errors`), 22 niebezpieczne wyłączenia na 41 włączeń (dysk bez PLP), zużycie 49% przy 73,8 TB zapisu (numer seryjny sugeruje produkcję w sierpniu 2025), średnio ok. 33 KB na polecenie zapisu; kontroler Maxio (PCI `0x1e4b`), najpewniej bez własnej pamięci DRAM. Od 20.12 wieczorem dysk przyjął ok. 253 GB zapisu, a pliki zapisane w VM 107 to szac. 60–110 GB — ZFS z maszynami mnoży zapisy szac. 2–3 razy (do zmierzenia). „Power On Hours” (1592) to nie czas kalendarzowy — NVMe może nie liczyć czasu w stanach uśpienia. Wniosek: dysk nie jest uszkodzony, ale jest zużyty i ma jeden błąd danych — wymiana wcześniej, przed przeniesieniem baz Alfreda (DESIGN.md, sekcja 6 pkt 25). Do sprawdzenia: `zpool status -v` (czy błąd trafił w dane), stan łącza PCIe, scrub.
- **Rodzeństwo HT:** w HPS-ie vCPU k i k+5 (k = 0–4), w usługach — 10+k i 17+k (k = 0–6) to wątki tego samego rdzenia hosta. Rdzenie zarezerwowane dla poleceń wybierać parami (np. vCPU 10 i 17).
- **Kopie zapasowe:** osobne zadanie dla VM 107 — co tydzień w niedzielę o 03:00 (po obecnym zadaniu z 01:00), 4 ostatnie kopie (najstarsza ma najwyżej ok. 28 dni; retencja zadania ma pierwszeństwo przed `keep-all=1` magazynu), z obrazem tymczasowym na NVMe (*fleecing*), żeby wolny udział na dyskach HDD nie spowalniał zapisów maszyny w trakcie kopii. Bazy osobno, codziennie na QNAP-ie (DESIGN.md pkt 3.3.G). Obecne zadanie obejmuje tylko maszyny 100–102, więc nie trzeba z niego niczego wyłączać. Pamięć L1 (Redis) nie trafia do kopii — kopia maszyny obejmuje tylko dyski.
  ```bash
  pvesh create /cluster/backup --vmid 107 --storage newton-backups --schedule 'sun 03:00' --mode snapshot --compress zstd --fleecing enabled=1,storage=local-zfs --prune-backups keep-last=4 --notes-template '{{guestname}}' --notification-mode notification-system --comment 'Alfred (VM 107): retencja do 30 dni'
  cat /etc/pve/jobs.cfg
  ```

## 4. Budżet pamięci węzłów

Szacunek w GiB, najgorszy przypadek:

| Węzeł (ok. 252 GiB) | Obecne maszyny | VM 107 | Host i część ARC | Zapas |
| :--- | :--- | :--- | :--- | :--- |
| 0 | 104 (TrueNAS 80, OPNsense 16, ingress 8) | 80 (HPS i usługi Alfreda) | ok. 25 | ok. 40 |
| 1 | 128 (4 × 32) | 80 (modele) | ok. 25 | ok. 20 |

- **Dziś pamięci jest dużo** (Proxmox: ok. 170 GB zajęte z ok. 504 GiB; maszyny na węźle 1 zajmują 40 GB), bo debian-kruchy, docker i webtop używają po 1–3 GB z 32 GB. Budżet liczy jednak najgorszy przypadek każdego węzła osobno: z czasem te maszyny mogą zająć całą przydzieloną pamięć, a pamięć VM 107 jest przypięta (`policy=bind`) i nie sięgnie do drugiego węzła hosta. Gdy węzeł się zapełni, jądro zwalnia pamięć podręczną, a w ostateczności zabija proces (OOM) — także proces całej maszyny.
- **Część modeli** (szac.): Bocian S 1.01 — wagi IQ3_S 18,4 GB; osadzenia warstwowe `ple-Q4_0` (11,5 GB) czytane z dysku na żądanie bez straty szybkości, więc w RAM ok. 19–20 GB; Qwen3.8-27B — Q8_0 29 GB (UD-Q4_K_M 16,6 GB); pamięć podręczna KV w tmpfs ok. 10–20 GB — razem ok. 46–69 GB, więc 80 GB wystarcza także z Qwenem w Q8.
- **Przy 96 GB** zapas węzła 1 spadłby do kilku GiB. Jeśli modele będą potrzebowały więcej: `numa1` z `policy=preferred` (gdy zabraknie miejsca, część pamięci trafi na węzeł 0 — wolniej, ale bez OOM) albo mniej pamięci w pozostałych maszynach węzła 1.
- **Host i ARC:** z odczytów z 20.12 razem ok. 45 GiB (ARC 30,5 GiB i ok. 14 GiB reszty hosta), czyli ok. 20–25 GiB na węzeł.

## 5. Jedna maszyna czy kilka — porównanie

| Kryterium | Jedna maszyna (wybrana) | Osobne maszyny (usługi, modele, HPS) |
| :--- | :--- | :--- |
| NUMA i szybkość | tak samo dobrze: dwa węzły gościa, pamięć przypięta do węzłów hosta, każdy vCPU przypięty skryptem, a w gościu każda grupa usług na swoim węźle | tak samo dobrze, prościej: każda maszyna na jednym węźle, standardowe opcje Proxmoksa, bez skryptu i bez pilnowania węzłów w gościu |
| Pamięć | lepiej: jeden system, wspólna pamięć podręczna i biblioteki; usługi mogą w razie potrzeby wziąć pamięć z drugiego węzła | sztywny podział: pamięci jednej maszyny nie da się pożyczyć drugiej; każdy system to kilka GB narzutu |
| Komunikacja | lokalnie (localhost, gniazda Unix) | sieć wirtualna — ułamki milisekundy, bez znaczenia przy modelach |
| Izolacja | barierą jest jądro gościa: kontenery (osobne przestrzenie nazw, bez uprawnień), sieci Dockera z regułami dla usług, osobne bazy i katalogi | barierą jest hypervisor: maszyna z modelami i HPS nie mają żadnej drogi do internetu |
| Utrzymanie | jeden system do aktualizacji; restart zatrzymuje wszystko, także HPS | kilka systemów; restart jednej maszyny nie dotyka pozostałych |

**Czy Bocian S albo Qwen mogą wysłać prywatne dane na zewnątrz?** Same wagi niczego nie wysyłają: model zwraca tylko tekst, a połączenia sieciowe nawiązuje program. Realne zagrożenia:
1. **Narzędzia i wstrzykiwanie poleceń** — model wywołuje narzędzie, które coś wysyła. Chronią przed tym `SafetyPolicy`, lista narzędzi i `egress_guard` (DESIGN.md pkt 1.4, 3.3.E), niezależnie od liczby maszyn.
2. **Surowe treści przemycone w „syntezie”** — np. dosłowne cytaty z L1 w danych wysyłanych do Gemini. Chroni sprawdzanie w `egress_guard` (zgodność z L1, test negatywny z pkt 1.9) — też niezależnie od liczby maszyn.
3. **Przejęty proces modelu** — np. spreparowany plik GGUF wykorzystujący błąd w `llama.cpp` (takie błędy w odczycie GGUF już zgłaszano). Tu osobna maszyna bez sieci daje najmocniejszą barierę. W jednej maszynie chronią: kontener modeli w sieci wewnętrznej bez wyjścia do internetu, bez uprawnień (`cap_drop: ALL`, osobny użytkownik, system plików tylko do odczytu), katalog modeli tylko do odczytu, sumy kontrolne plików i aktualny `llama.cpp`. Wyjście poza te ograniczenia wymagałoby dodatkowo błędu w jądrze.

**Wniosek:** pod względem NUMA kilka maszyn nie jest wyraźnie lepsze, a pamięć jedna maszyna wykorzystuje lepiej. Osobne maszyny dają głównie mocniejszą izolację (hypervisor zamiast jądra) i niezależne restarty. Przy zabezpieczeniach z rozdz. 3.2 jedna maszyna jest rozsądnym wyborem. Zostaje ryzyko, że biometria i surowe transkrypcje leżą w tej samej maszynie co usługa z dostępem do internetu (`egress_guard`) — chronią je uprawnienia i izolacja usług, a nie hypervisor. Gdyby to kiedyś przestało wystarczać, kod jest ten sam (kontenery), więc HPS albo modele można przenieść do osobnej maszyny.
