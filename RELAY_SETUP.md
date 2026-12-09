# relay 설정 가이드

도어락이 직방 클라우드 대신 집 안의 relay로 접속하도록 바꾸고, Home Assistant에 연결하는 절차입니다.

- **HAOS(Home Assistant OS)라면** 아래 [빠른 설치](#빠른-설치-haos)를 순서대로 따라 하면 됩니다.
- Docker, 리눅스 서버, HA Container 등 그 밖의 환경은 [다른 설치 방식](#다른-설치-방식)을 보세요.

## 빠른 설치 (HAOS)

준비물

- HAOS가 설치된 Home Assistant
- 직방 도어락(아래 설명은 SHP-DP960SG 기준)
- 노트북 또는 휴대폰 한 대(Windows, macOS, 아이폰, 안드로이드 중 하나)
- 집 WiFi 이름과 비밀번호
- 직방 계정(선택 — 직방 앱을 계속 쓰려면 필요)

### 1. Duck DNS 도메인 만들기

1. [duckdns.org](https://www.duckdns.org/)에 로그인합니다(GitHub, Google 계정 등).
2. `sub domain` 칸에 원하는 이름을 넣고 **add domain**을 누릅니다. 예: `mylock` → `mylock.duckdns.org`
3. 만든 도메인 줄의 **current ip** 칸에 HA의 **내부 IP**(예: `192.168.0.10`)를 넣고 **update ip**를 누릅니다.
   HA 내부 IP는 HA → 설정 → 시스템 → 네트워크에서 확인합니다.
4. 페이지 위쪽의 **token** 값을 복사해 둡니다(2단계에서 씁니다).

![Duck DNS 도메인](docs/images/duckdns-site.png)

### 2. Duck DNS 앱으로 인증서 받기

1. HA → 설정 → 앱 → 앱 스토어에서 **Duck DNS**를 설치합니다.
2. **구성** 탭에서 다음을 넣고 저장합니다.
   - **Domains**: 1단계에서 만든 도메인(`mylock.duckdns.org`)
   - **Token**: 1단계에서 복사한 token
   - **Let's Encrypt** 를 펼쳐서 **accept_terms** 켜기
   - 아래쪽 **사용하지 않는 선택적 구성 옵션 표시**를 켜고, **ipv4** 칸에 1단계와 같은 HA 내부 IP 입력

   > **ipv4는 꼭 넣으세요.** 비워 두면 앱이 5분마다 도메인 IP를 공인 IP로 바꿔 버려서, 도어락이 relay를
   > 찾지 못합니다.

   ![Duck DNS 구성](docs/images/duckdns-config.png)
3. **정보** 탭에서 **부팅 시 자동 시작**을 켜고 **시작**을 누릅니다.
4. **로그** 탭 마지막에 `Creating fullchain.pem...` 다음 `+ Done!`이 보이면 인증서 발급 성공입니다.

   ![Duck DNS 로그](docs/images/duckdns-log.png)

> 이미 Duck DNS 앱을 HA 원격 접속용(공인 IP)으로 쓰고 있다면 같은 앱에 내부 IP를 넣을 수 없습니다(ipv4는 앱의
> 모든 도메인에 적용됩니다). 이 경우 [다른 설치 방식](#다른-설치-방식)의 도메인·인증서 항목을 참고하세요.

### 3. 직방 도어락 relay 앱 설치

1. 아래 버튼을 누르면 내 HA에 relay 앱 저장소가 추가됩니다.

   [![앱 저장소 추가](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2F3735943886%2Fzigbang_relay)

   버튼이 안 되면: HA → 설정 → 앱 → 앱 스토어 → 우측 상단 ⋮ → 저장소 →
   `https://github.com/3735943886/zigbang_relay` 추가.
2. 앱 스토어에서 **Zigbang Doorlock Relay**를 설치합니다.
3. **구성** 탭 맨 아래 **네트워크**에서 포트를 확인합니다.
   - 기본값은 `18883`(도어락 접속용), `5683`(UDP)입니다. 다른 앱과 겹치지 않으면 그대로 둡니다.
   - 겹치면 비어 있는 포트(예: `28883`)로 바꾸고 저장합니다.
   - **이 두 숫자를 적어 두세요.** 6단계에서 도어락에 넣습니다.

   ![relay 앱 포트](docs/images/relay-network.png)
4. 위쪽 구성(모드, 인증서)은 기본값 그대로 둡니다. 기본 모드 `shadow`는 직방 앱도 계속 쓸 수 있는 방식입니다.
   (직방 클라우드 없이 완전히 로컬로만 쓰려면 `decloud` — 이때 직방 앱은 쓸 수 없습니다.)
5. **정보** 탭에서 **부팅 시 자동 시작**을 켜고 **시작**을 누릅니다.

### 4. relay 앱이 정상인지 확인

- **정보** 탭에 `실행 중`이 표시되고,
- **로그** 탭에 `relay 시작 — routes=2`(decloud는 `routes=1`)가 보이면 성공입니다.

![relay 앱 실행 중](docs/images/relay-running.png)

앱이 바로 멈추면 로그를 보세요. 대부분 인증서를 못 찾는 경우이니 2단계 로그를 다시 확인합니다.

### 5. (선택) 도메인이 HA를 가리키는지 확인

집 WiFi에 연결된 PC에서 명령 프롬프트(또는 터미널)를 열고 실행합니다.

```
ping mylock.duckdns.org
```

대괄호 안의 IP가 HA 내부 IP면 정상입니다.

![ping 확인](docs/images/ping.png)

- 공인 IP가 나오면: 2단계의 **ipv4** 설정을 확인합니다.
- 도메인을 찾을 수 없다고 나오면: 일부 공유기는 사설 IP를 돌려주는 DNS 응답을 막습니다(DNS rebinding 보호).
  공유기 설정에서 이 도메인을 예외로 넣으세요.

### 6. 도어락 프로비저닝

도어락에 "이제부터 직방 서버 대신 내 도메인으로 접속하라"고 넣는 단계입니다.

#### 6-1. provision 프로그램 받기

[Releases](https://github.com/3735943886/zigbang_relay/releases) 페이지에서 기기에 맞는 파일을 받습니다.

| 기기 | 준비 | 파일 |
|---|---|---|
| Windows 노트북 | — | `provision-windows-amd64.zip` |
| Mac (Apple Silicon / Intel) | — | `provision-macos-arm64` / `provision-macos-amd64` |
| 아이폰 | App Store에서 [iSH](https://ish.app/) 설치 | `provision-linux-i686` |
| 안드로이드 | [Termux](https://termux.dev/) 설치 | `provision-linux-arm64` |

**Windows**

1. `provision-windows-amd64.zip`을 받아 압축을 풉니다.
2. `provision.exe`를 실행합니다. "Windows의 PC 보호"가 뜨면 **추가 정보** → **실행**을 누릅니다
   (서명되지 않은 프로그램이라 뜨는 경고입니다).

   ![Windows PC 보호](docs/images/provision-win-smartscreen.png)

**아이폰(iSH)**

1. 휴대폰이 집 WiFi(인터넷 되는 상태)에 연결된 상태에서, Releases 페이지의 `provision-linux-i686`을 길게 눌러
   **링크 복사**를 누릅니다.

   ![링크 복사](docs/images/provision-ios-copylink.png)
2. iSH를 열고 `wget ` 뒤에 복사한 링크를 붙여 넣어 받은 다음, 실행합니다.
   ```
   wget 붙여넣은링크
   chmod +x provision-linux-i686
   ./provision-linux-i686
   ```

**안드로이드(Termux)**: 아이폰과 같은 방법으로 `provision-linux-arm64`의 링크를 복사한 뒤 Termux에서 실행합니다.
```
curl -LO 붙여넣은링크
chmod +x provision-linux-arm64
./provision-linux-arm64
```

**Mac**: 터미널에서 실행합니다. 실행이 막히면 `xattr -d com.apple.quarantine provision-macos-arm64`를 먼저 실행합니다.
```
cd ~/Downloads
chmod +x provision-macos-arm64
./provision-macos-arm64
```

#### 6-2. 값 입력

프로그램이 차례로 물어봅니다.

| 질문 | 입력 |
|---|---|
| 직방 계정 로그인ID | 직방 앱 아이디. 계정이 없거나 decloud로 쓸 거면 그냥 엔터 |
| 비밀번호 | (아이디를 넣었을 때만) 직방 앱 비밀번호 |
| 브로커 호스트 | 1단계 도메인(`mylock.duckdns.org`). **아이디를 넣었을 때 여기서 엔터를 치면 직방 서버로 등록되니 꼭 입력** |
| 포트 | 3단계에서 적어 둔 도어락 접속용 포트(기본 `18883`) |
| 브로커 호스트2 | 그냥 엔터 |
| 포트2 | 3단계의 UDP 포트. 기본 `5683`이면 그냥 엔터 |
| SSID / 비밀번호 | 도어락이 접속할 집 WiFi 이름과 비밀번호 |

![Windows에서 입력한 모습](docs/images/provision-win.png)

입력이 끝나면 화면에 `도어락 SoftAP 대기 중`이 표시되고 멈춰 있습니다. 정상입니다.
(그 위에 `도달 불가` 경고가 보여도 계속 진행됩니다.)

<img src="docs/images/provision-ios-ish.png" alt="아이폰 iSH에서 입력한 모습" width="320">

#### 6-3. 도어락 리셋하고 연결

1. 도어락을 리셋합니다. SHP-DP960SG 기준: 문을 연 상태에서 `reg` 버튼을 5초간 누릅니다. 비밀번호를 물으면
   등록된 비밀번호와 `#`을 누릅니다. 도어락이 재연동 대기 상태(자체 WiFi 송출)가 됩니다.
2. 작업 중인 노트북·휴대폰의 WiFi를 **도어락이 송출하는 WiFi**로 바꿉니다. 연결되면 나머지는 자동으로 진행됩니다.
3. 화면에 `커미셔닝 완료`가 표시되면 노트북·휴대폰의 WiFi를 원래 집 WiFi로 되돌립니다.

> **중요!** 도어락을 단순히 WiFi 설정 모드로 바꾸면 안 됩니다. 꼭 위의 리셋을 해야 합니다.
> 이 리셋은 연동 정보만 초기화하며, 등록된 카드·지문·비밀번호는 그대로 남습니다.

실패하면 provision을 다시 실행하고 6-2부터 반복합니다. `공장초기화(페어링모드) 후 재시도` 오류는 리셋이 안 된
상태입니다. 실행 폴더에 남는 `.log` 파일은 문의할 때 첨부하세요.

### 7. 직방 도어락 통합구성요소 설치

1. 아래 버튼으로 HA에서 통합구성요소를 열고 **설치**합니다.

   [![HACS에서 열기](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=3735943886&repository=zigbang_doorlock&category=integration)

   ![통합구성요소 설치](docs/images/integration-install.png)
2. 설치가 끝나면 **설정**을 누릅니다(HA 재시작을 요구하면 재시작 후 설정 → 기기 및 서비스 → 통합 구성요소
   추가 → "Zigbang Doorlock").
3. relay 방식에서 **외부 (권장)** 를 고릅니다.

   ![relay 방식 선택](docs/images/integration-relay-choice.png)
4. 호스트와 포트는 자동으로 채워집니다. 그대로 **확인**을 누릅니다.

   ![외부 relay](docs/images/integration-external.png)
5. 직방 계정은 선택입니다. 직방 앱을 계속 쓴다면 넣고, 아니면 비워 둡니다(나중에 옵션에서 바꿀 수 있습니다).

![설치 완료](docs/images/integration-done.png)

### 8. 완료 확인

- 도어락이 relay에 접속하면 HA에 도어락 기기가 **자동으로 추가**됩니다. 그 기기의 **relay 연결** 센서가 켜져
  있으면 성공입니다. 계정을 넣었다면 **직방 계정 등록** 센서도 몇 분 안에 켜집니다.
- relay 앱 로그에서도 `도어락 TLS OK`로 접속을 확인할 수 있습니다.
- 도어락이 나타나지 않으면: 5단계 ping 확인 → 6-2에서 넣은 도메인·포트가 3단계와 같은지 → 도어락 리셋 후 6단계
  다시 진행.

---

## 다른 설치 방식

HAOS가 아니거나, relay를 HA 밖에서 따로 돌리고 싶을 때의 방법입니다. 전체 흐름은 위와 같고
(도메인 → 인증서 → relay → 프로비저닝 → 통합구성요소), 도메인·인증서·relay 부분만 다릅니다.

relay/provision 바이너리와 Docker 이미지는 [zigbang_relay](https://github.com/3735943886/zigbang_relay)
([Releases](https://github.com/3735943886/zigbang_relay/releases), [Docker Hub](https://hub.docker.com/r/3735943886/zigbang-relay))에서
받습니다. Docker/바이너리용 설정 파일은 이 저장소의 [`docker/`](docker/)에 있습니다.

| 방법 | 실행 위치 | HA 재시작·업데이트·장애 시 |
|---|---|---|
| HA App (빠른 설치) | HAOS/Supervised | relay 계속 동작 |
| Docker | 리눅스 머신 | relay 계속 동작 |
| 바이너리(systemd) | 리눅스 머신 | relay 계속 동작 |
| 내장 | HA 안 | relay도 함께 멈춤 |

모든 방법에서 도어락이 접속하는 포트는 18883/TCP, 5683/UDP(바꿀 수 있음)이고, 통합구성요소는 관찰 포트
9883으로 relay에 연결합니다. 9883은 로컬신뢰망 밖에서 접근할 수 없게 하세요.

### 도메인

relay에 쓸 도메인을 하나 준비합니다. 무료 DDNS([DuckDNS](https://www.duckdns.org/),
[afraid.org](https://freedns.afraid.org/))나 보유한 도메인의 서브도메인(예: `relay.example.com`) 모두 됩니다.
A레코드에 relay를 실행할 머신의 IP를 지정합니다(사설 IP 권장). Cloudflare 등 프록시형 DNS라면 "DNS only"로
설정하세요. 공인 IP로 지정했는데 내부망에서 접속되지 않으면(공유기 NAT 루프백 미지원) 사설 IP로 바꾸거나
공유기/내부 DNS에서 이 도메인만 사설 IP로 응답하게 합니다.

### 인증서

도어락은 공인 CA가 발급하고 호스트명이 일치하는 인증서만 받습니다.

- **HAOS**: 빠른 설치의 Duck DNS 앱 대신 "Let's Encrypt" 앱을 써도 됩니다. 인증서가 `/ssl/fullchain.pem`,
  `/ssl/privkey.pem`에 저장되고 갱신도 앱이 처리합니다.
- **그 외**: certbot으로 발급합니다.
  ```bash
  sudo apt install certbot
  sudo certbot certonly --standalone -d relay.example.com
  ```
  인증서는 `/etc/letsencrypt/live/relay.example.com/`에 생깁니다. relay가 읽는 위치로 복사하고, 갱신 때도
  복사되도록 deploy hook을 둡니다(아래 Docker 참고).

> Nginx Proxy Manager, Traefik, Caddy 등으로 이미 도메인과 인증서를 관리하고 있다면 그 도메인을 써도 됩니다.
> 프록시에서 18883/TCP, 5683/UDP를 TLS 종료 없이 그대로(패스스루) relay로 전달하고, 인증서 파일을 relay에
> 복사해 넣습니다.

### Docker

```bash
mkdir -p /opt/zigbang-relay/certs
cp -r docker/rules /opt/zigbang-relay/rules
cp docker/relay.toml.example /opt/zigbang-relay/relay.toml
sudo install -m 0644 /etc/letsencrypt/live/relay.example.com/fullchain.pem /opt/zigbang-relay/certs/
sudo install -m 0640 /etc/letsencrypt/live/relay.example.com/privkey.pem   /opt/zigbang-relay/certs/
```

`/opt/zigbang-relay/relay.toml`을 수정합니다.
- `cert_name`: 준비한 도메인
- 각 `[[route]]`의 `mode`: `shadow` 권장(기본값 `proxy`). 직방 클라우드 없이 쓰려면 `decloud`(직방 앱 사용
  불가, 계정 불필요 — 이때 `upstream`과 UDP route는 쓰이지 않습니다)
- 관찰 포트를 바꾸려면 `observer`(기본 `0.0.0.0:9883`)

```bash
docker run -d --restart=always --name zigbang-relay \
  --user $(id -u):$(id -g) \
  -p 18883:18883 -p 5683:5683/udp -p 9883:9883 \
  -v /opt/zigbang-relay:/data \
  3735943886/zigbang-relay:stable
docker logs -f zigbang-relay   # relay 시작 — routes=2 확인
```
`--user`에 지정한 유저가 `/opt/zigbang-relay`에 쓰기 권한이 있고 `certs/privkey.pem`을 읽을 수 있어야 합니다.

인증서 자동 갱신 — `/etc/letsencrypt/renewal-hooks/deploy/zigbang-relay.sh`를 만들고 `chmod +x`:
```bash
#!/usr/bin/env bash
set -e
D=relay.example.com
if [[ "$RENEWED_LINEAGE" == *"/$D" ]]; then
  install -m 0644 "$RENEWED_LINEAGE/fullchain.pem" /opt/zigbang-relay/certs/fullchain.pem
  install -m 0640 "$RENEWED_LINEAGE/privkey.pem"   /opt/zigbang-relay/certs/privkey.pem
fi
```
인증서가 바뀌면 relay가 재시작 없이 새 인증서를 사용합니다.

### 바이너리(systemd)

Docker와 같은 폴더 구성(`/opt/zigbang-relay/`의 `relay.toml`, `rules/`, `certs/`)을 준비하고 `relay.toml`을
같은 방법으로 수정한 뒤, 아키텍처에 맞는 relay 바이너리를 받습니다(`relay-linux-amd64`/`arm64`/`armv7`/`armv6`).

```bash
curl -L -o /opt/zigbang-relay/relay \
  https://github.com/3735943886/zigbang_relay/releases/latest/download/relay-linux-arm64
chmod +x /opt/zigbang-relay/relay
```

`/etc/systemd/system/zigbang-relay.service`:
```ini
[Unit]
Description=Zigbang doorlock relay
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
# /opt/zigbang-relay 소유 유저
User=pi
WorkingDirectory=/opt/zigbang-relay
ExecStart=/opt/zigbang-relay/relay relay.toml
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now zigbang-relay
journalctl -u zigbang-relay -f   # relay 시작 — routes=2 확인
```
인증서 자동 갱신은 Docker의 deploy hook을 그대로 사용합니다.

### 내장

relay를 따로 실행하지 않고 HA 안에서 돌립니다. HA가 재시작·종료되면 relay도 멈춥니다.

- 인증서를 HA 설정 폴더의 `zigbang_doorlock/certs/fullchain.pem`, `zigbang_doorlock/certs/privkey.pem`에
  둡니다(HAOS에서 Duck DNS·Let's Encrypt 앱을 쓰면 생략, `/ssl/` 경로가 자동으로 채워짐). 갱신 때 이 위치로
  복사되도록 Docker의 deploy hook에서 복사 경로만 바꿔 사용합니다.
- HA가 18883/TCP, 5683/UDP를 직접 엽니다. 같은 머신에서 다른 relay가 이 포트를 쓰고 있으면 먼저 중지하세요.
  HA를 Docker로 실행 중이면 `--network=host`여야 합니다.

### 통합구성요소 설정 상세

통합구성요소는 Linux x86_64/aarch64에서 실행되는 HA만 지원합니다(내장 relay 바이너리를 담은 `zigbang-relay`
패키지를 함께 설치하기 때문이며, 외부 relay를 써도 마찬가지입니다). 수동 설치는 `custom_components/zigbang_doorlock`을
HA의 `config/custom_components/`에 복사 후 재시작합니다.

- **외부**
  - 호스트: HA App이면 앱 호스트명(자동으로 채워짐), Docker/바이너리면 relay 머신의 IP
  - 포트: `9883`(relay의 `observer`를 바꿨다면 그 값)
  - relay 사용자명/비밀번호: relay에 관찰 포트 인증(`observer_user`/`observer_pass`)을 설정한 경우만
- **내장**
  - relay 도메인: 준비한 도메인
  - 인증서/개인키 경로: 위 "내장"에서 둔 경로(기본값 그대로면 수정 불필요)
  - 고급(접힘): 18883/5683이 아닌 포트를 쓸 경우 포트 변경, 모드는 기본 `shadow`
    (`decloud`를 고르면 다음 계정 단계 없이 끝납니다)
- **직방 계정**(선택): 아이디/비밀번호를 넣거나 둘 다 비웁니다(IMEI는 비워도 됨). decloud라면 비우세요.
  나중에 통합구성요소 **옵션 → 직방 계정**에서 추가·변경·삭제할 수 있습니다.

통합구성요소를 프로비저닝보다 먼저 설정해도 됩니다. 도어락은 relay에 처음 접속할 때 자동으로 추가됩니다.
내장을 선택했는데 "재시도 중"이면 HA 로그에서 원인(인증서 경로, 포트 사용 중 등)을 확인하세요.

### provision 명령줄 옵션

인자 없이 실행하면 6-2처럼 차례로 물어보고, 인자로 한 번에 넣을 수도 있습니다(전체: `--help`).

```bash
./provision-linux-amd64 \
  --login-id 직방계정ID --login-pass 비번 \
  --service-url relay.example.com --service-port 18883 \
  --service-url2 relay.example.com --service-port2 5683 \
  --home-ssid 우리집WiFi --home-pass WiFi비번
```

| 옵션 | 설명 |
|---|---|
| `--service-url`, `--service-port` | 도어락에 넣을 relay 주소(TCP). 도메인 + `18883` |
| `--service-url2`, `--service-port2` | 도어락에 넣을 relay 주소(UDP). 도메인 + `5683` |
| `--login-id`, `--login-pass` | 직방 계정 |
| `--home-ssid`, `--home-pass` | 도어락이 접속할 집 WiFi |
| `--auth-mode` | 집 WiFi 인증방식. 기본 `1`(WPA) 유지 |
| `--name` | 도어락 표시 이름(기본 `ZigbangLock`) |
| `--handshake-only` | 도어락 상태를 바꾸지 않고 연결만 확인 |
| `--legacy` | 구형 모델에서 기본 설정으로 실패할 때 시도 |

그 밖의 provision 파일: Linux `provision-linux-amd64`/`arm64`/`armv7`/`armv6`, 32비트 x86 `provision-linux-i686`.

- 직방 계정이 있다면 decloud로 쓰더라도 넣어 두세요. 나중에 relay를 shadow/proxy로 바꿨을 때 도어락이 relay를
  거쳐 직방 서버에 접속하면서 계정에 등록됩니다. 계정 없이 프로비저닝한 도어락은 나중에 직방에 등록할 수
  없으므로, 그때는 리셋 후 계정을 넣어 다시 프로비저닝해야 합니다.
- 다른 모델은 제조사 설명서의 리셋 절차를 따르세요.

## 운영

- **도어락 절전**: 도어락이 relay에 오래 연결하지 못하면 절전 상태에 들어가며, relay가 다시 실행돼도
  스스로 재접속하지 않습니다. 문을 열었다 닫거나 키패드를 누르면 재접속합니다.
- **내장 방식**: relay가 HA와 함께 시작·종료됩니다. HA를 재시작하면 도어락 연결이 잠시 끊기고, HA가 오래
  꺼져 있으면 위의 절전 상태가 됩니다.
- **인증서 갱신**: HAOS의 Duck DNS·Let's Encrypt 앱은 자동입니다. 그 외에는 deploy hook으로 relay가 읽는
  위치에 복사되는지 확인하세요.
- **relay 방식 변경**(같은 머신에서): 두 relay는 같은 포트를 쓰므로 동시에 실행할 수 없습니다.
  - 외부 → 내장: 외부 relay 중지 → 통합구성요소 옵션에서 "내장" 저장
  - 내장 → 외부: 통합구성요소 옵션에서 "외부" 저장 → 외부 relay 시작
- **외부 relay 업데이트**: relay 바이너리와 `rules/`는 버전을 맞춰야 합니다. HA App 0.1.14부터는 규칙이 App에
  들어 있어 업데이트만 하면 됩니다. Docker/바이너리는 이 저장소의 [`docker/rules/`](docker/rules/)를 다시 복사해
  기존 `rules/`를 덮어쓰세요(Docker는 `rules_file = "/rules"`로 이미지에 든 규칙을 쓰면 복사가 필요 없습니다).
  - **App 0.1.13 이하에서 0.1.14로 올릴 때**: 구성 형식이 바뀌어 예전 항목은 무시되고 `mode: shadow`,
    `/ssl/fullchain.pem`·`/ssl/privkey.pem`으로 시작합니다. 다른 모드나 인증서 경로를 쓰고 있었다면 구성 탭에서
    다시 설정하세요. `/data/rules/`는 지워도 됩니다.
  - **0.1.10 이상으로 올릴 때**: 기기 식별이 `rules/`로 옮겨져서, 예전 `rules/`를 그대로 두면 HA에서
    도어락이 인식되지 않고 명령도 전달되지 않습니다. 또 세션 이벤트 형식이 바뀌어 이 통합구성요소
    0.4.3 이상이 필요합니다(통합구성요소를 먼저 업데이트).
  - **shadow/decloud 모드라면**: 예전 relay가 저장한 `replay_store`(`state/replay.json`)에는 원격 열림
    명령이나 지운 키가 남아 있을 수 있습니다. relay를 멈추고 이 파일을 지운 뒤 시작하세요(다음 키 동기화 때
    다시 채워집니다). 내장 방식은 통합구성요소 0.4.4부터 자동으로 한 번 지웁니다.
