# Phone Remote

`PyQt6` + `agent-device` 기반의 **데스크탑 플로팅 미니 리모컨 & 시스템 트레이 앱**입니다.  
PC 작업 중 화면 구석에 작은 리모컨을 띄워두고 무선 ADB로 연결된 안드로이드 폰(유튜브, 유튜브 뮤직, 릴스/쇼츠, 기본 조작 등)을 마우스 클릭만으로 제어할 수 있습니다.

---

## 주요 기능

- **트레이 + 항상 위 플로팅 위젯 (단일 인스턴스)**: 창 닫기(`X`) 또는 `—` 버튼으로 시스템 트레이로 최소화하고, 트레이 아이콘 클릭 또는 앱 재실행 시 기존 창을 앞으로 띄워 트레이 중복 생성을 방지
- **실시간 재생 제목창 (`MarqueeLabel`)**: `adb shell dumpsys media_session`으로 현재 재생 중인 곡/영상 제목과 아티스트(`▶ 제목 — 아티스트`)를 읽어 표시(유튜브 쇼츠 `snapshot` 폴백 지원)하며, 길이가 창 폭을 넘으면 왼쪽으로 부드럽게 순환 스크롤
- **OS 미디어 & 볼륨 제어**: `agent-device hardware-button`을 통해 앱 종류에 관계없이 이전/재생·일시정지/다음/볼륨±/음소거 제어, 유튜브 영상용 **가로/세로 자동 대응 `⏪ -10s` / `⏩ +10s` 더블탭 탐색** 지원
- **스와이프 & 네비게이션**: 상/하/좌/우 스와이프(쇼츠·릴스 넘김, 스크롤), 중앙 탭, 뒤로가기(`back`), 홈(`home`), 최근 앱(`app-switcher`)
- **빠른 앱 실행 & 프리셋**: `presets.json`으로 자주 여는 앱과 화면 해상도별 스와이프 좌표 커스터마이징
- **원클릭 무선 ADB 연결 & 기기 자동 감지**: 위젯 상단에 폰 IP만 입력하고 `무선 연결`을 누르면 `30000~49999` 포트를 스캔(`nmap` 또는 Python 비동기 폴백)해 자동 `adb connect`하고 기기 목록을 갱신하며, 마지막 입력 IP도 자동 기억 (`agent-device` 세션도 기기 시리얼별 자동 격리)

---

## 프로젝트 구조

```text
device-test/
├── app.py               # 진입점 (QApplication, 단일 인스턴스, 트레이 + 위젯 + 모니터 초기화)
├── single_instance.py   # QLocalServer/Socket 기반 단일 인스턴스 및 창 소환 가드
├── ui_widget.py         # 플로팅 위젯(RemoteWindow), 마퀴 제목창(MarqueeLabel), 트레이(RemoteTray)
├── adb_connector.py     # 무선 ADB 포트 스캔(30000~49999) 및 IP 자동 연결/저장
├── device_worker.py     # 비동기 CLI 명령 큐(CommandQueueWorker) 및 디바이스 파서
├── media_monitor.py     # adb dumpsys media_session 백그라운드 폴링 및 파서
├── presets.py           # presets.json 로더 및 기본값 폴백
├── presets.json         # 빠른 앱 실행 목록 및 스와이프 좌표 설정
├── phone-remote.svg     # 앱/트레이 런처용 벡터 아이콘
└── tests/
    └── test_remote.py   # 단위 테스트 (unittest)
```

---

## 사전 요구사항

- **OS**: Linux 데스크탑 환경 (KDE Plasma / Wayland 환경 검증 완료)
- **Python**: 3.10 이상 + `PyQt6`
- **Node.js & `agent-device`**: `agent-device` CLI 설치 필요
- **Android Platform Tools**: `adb` (`/usr/bin/adb` 등 PATH에 존재)

```bash
# PyQt6 설치
pip install PyQt6

# agent-device 전역 설치
npm install -g agent-device

# adb 설치 (Ubuntu / Debian 계열 예시)
sudo apt update && sudo apt install -y adb
```

---

## 안드로이드 무선 디버깅(ADB) 설정 방법

PC와 스마트폰이 **동일한 Wi-Fi 네트워크**에 연결되어 있어야 합니다.

### 1. 개발자 옵션 활성화 (최초 1회)
1. 폰에서 **설정 → 휴대전화 정보 → 소프트웨어 정보**로 이동합니다.
2. **빌드 번호**를 7번 연속으로 탭합니다. ("개발자 모드를 켰습니다" 메시지 확인)
3. **설정** 최하단에 새로 생긴 **개발자 옵션**으로 들어갑니다.

### 2. 방법 A — 케이블 없이 바로 연결 (Android 11 이상 권장)
1. **개발자 옵션 → 무선 디버깅** 스위치를 켭니다. (이 Wi-Fi 네트워크에서 항상 허용 체크)
2. **무선 디버깅** 글자를 탭해 상세 화면으로 들어갑니다.
3. **페어링 코드로 기기 페어링**을 누르면 `IP 주소 및 포트`와 `6자리 페어링 코드`가 표시됩니다.
4. PC 터미널에서 페어링을 진행합니다:
   ```bash
   adb pair <폰_IP>:<페어링_포트>
   # 예: adb pair 172.30.1.98:37123
   # Enter pairing code: 화면에 나온 6자리 숫자 입력
   ```
5. 페어링이 끝나면 **무선 디버깅 상세 화면(이전 화면)에 표시된 `IP 주소 및 포트`**로 연결합니다 (페어링 포트와 다름에 주의):
   ```bash
   adb connect <폰_IP>:<연결_포트>
   # 예: adb connect 172.30.1.98:34215
   ```

### 3. 방법 B — USB 케이블 연결 후 무선 전환 (구형 Android 또는 대안)
1. **개발자 옵션 → USB 디버깅**을 켜고 PC와 USB 케이블로 연결합니다. (폰 화면의 허용 팝업 승인)
2. PC 터미널에서 TCP/IP 포트를 열고 연결합니다:
   ```bash
   adb tcpip 5555
   # 폰 Wi-Fi 상세 정보에서 IP 확인 후 USB 분리
   adb connect <폰_IP>:5555
   ```

### 4. 연결 확인
```bash
adb devices
agent-device devices
```
목록에 기기가 `booted=true`로 나타나면 준비 완료입니다.

> **참고**: 폰을 재부팅하거나 Wi-Fi를 껐다 켜면 무선 디버깅 포트가 바뀔 수 있습니다. 이 경우 위젯 상단에서 `무선 연결` 버튼을 누르거나(IP 입력 후 Enter) `adb connect <IP>:<새_포트>`를 실행한 뒤 `↻` 새로고침 버튼을 누르면 바로 다시 잡힙니다.

---

## Wi-Fi 고정 IP 설정 방법 (갤럭시 / Android 공통)

공유기가 매번 다른 IP(DHCP)를 주면 리모컨에 저장해 둔 IP를 다시 바꿔야 합니다. 집/사무실 Wi-Fi에서 폰 IP를 고정해 두면 이후엔 포트만 바뀔 때 위젯의 `무선 연결` 버튼 한 번으로 바로 연결됩니다.

### 1. 현재 네트워크 정보 먼저 확인하기
고정 IP로 바꿀 때 같은 대역의 게이트웨이를 그대로 써야 인터넷이 끊기지 않습니다.

- **삼성 갤럭시 (One UI)**: **설정 → 연결 → Wi-Fi** → 연결된 네트워크 오른쪽 **톱니바퀴(⚙) → 더보기**에서 **IP 주소**, **게이트웨이**, **서브넷 마스크(보통 `255.255.255.0`)**, **DNS** 확인
- **Android 공통 (순정/Pixel 계열)**: **설정 → 네트워크 및 인터넷 → 인터넷(Wi-Fi)** → 연결된 네트워크 오른쪽 **톱니바퀴(⚙)**에서 **IP 주소**, **게이트웨이**, **DNS** 확인

### 2. 폰에서 고정 IP 설정하기

#### 삼성 갤럭시 (One UI 기준)
1. **설정 → 연결 → Wi-Fi** → 연결된 Wi-Fi 오른쪽 **톱니바퀴(⚙)** 탭
2. 하단 **더보기** → **IP 설정**을 `DHCP`에서 **고정**으로 변경
3. 아래 항목 입력 후 **저장**:
   - **IP 주소**: 기존 대역과 앞 3자리(`192.168.0.x`, `172.30.1.x` 등)는 같게 하고 끝자리만 안 쓰는 번호(예: `.220`~`.240`대) 입력
   - **게이트웨이**: 1단계에서 확인한 게이트웨이 주소 그대로 입력 (예: `192.168.0.1` 또는 `172.30.1.254`)
   - **네트워크 접두어 길이**: 보통 `24` (`255.255.255.0`에 해당)
   - **DNS 1 / DNS 2**: 확인한 DNS 또는 `8.8.8.8` / `1.1.1.1`

#### Android 공통 (순정/Pixel 계열 기준)
1. **설정 → 네트워크 및 인터넷 → 인터넷(Wi-Fi)** → 연결된 Wi-Fi **톱니바퀴(⚙)** 탭
2. 우측 상단 **연필(수정) 아이콘** → **고급 옵션** 펼치기
3. **IP 설정**을 `DHCP`에서 **고정**으로 바꾼 뒤 위와 동일하게 **IP 주소 / 게이트웨이 / 네트워크 접두어 길이(`24`) / DNS** 입력 후 **저장**

### 3. 더 권장하는 방법 — 공유기 DHCP IP 고정 할당
폰에서 직접 고정 IP를 넣으면 간혹 다른 기기와 IP가 겹칠 수 있습니다. 공유기 관리자 페이지(예: ipTIME, ASUS 등)를 쓸 수 있다면:
1. 폰의 Wi-Fi 상세 설정에서 **MAC 주소 유형**을 `무작위 MAC` → **휴대전화 MAC**으로 변경 (공유기가 폰을 계속 같은 기기로 인식하게 함)
2. 공유기 설정의 **DHCP 주소 예약 / IP 고정 할당**에서 해당 MAC 주소에 원하는 IP를 고정
→ 폰은 기본 `DHCP` 상태로 둬도 항상 같은 IP를 받으며 충돌도 발생하지 않습니다.

---

## 실행 및 테스트

```bash
# 저장소 클론 후 이동
git clone https://github.com/lelalela/android-desktop-remote.git
cd android-desktop-remote

# 실행
python3 app.py

# 창 없이 시스템 트레이로만 시작
python3 app.py --start-hidden

# 단위 테스트 실행
python3 -m unittest discover -s tests -v
```

---

## Linux / KDE 앱 메뉴(`.desktop`) 등록 방법

단일 실행파일로 빌드하지 않고도 `.desktop` 파일을 등록하면 앱 런처(`Super` 키 검색), 바탕화면 바로가기, 시스템 자동 시작에 등록할 수 있습니다.

`~/.local/share/applications/phone-remote.desktop` 파일을 생성하고 경로(`/path/to/device-test`)를 본인 경로에 맞게 수정합니다:

```ini
[Desktop Entry]
Version=1.0
Type=Application
Name=Phone Remote
GenericName=Android Remote Control
Comment=Floating tray remote control for Android via agent-device
Exec=/usr/bin/python3 /path/to/device-test/app.py
Path=/path/to/device-test
Icon=/path/to/device-test/phone-remote.svg
Terminal=false
Categories=Utility;
StartupNotify=false
```

등록 및 검증:

```bash
chmod +x ~/.local/share/applications/phone-remote.desktop
desktop-file-validate ~/.local/share/applications/phone-remote.desktop
update-desktop-database ~/.local/share/applications
```

> **팁**: `device_worker.py`는 런처 환경에서 `~/.nvm/versions/node/*/bin/agent-device` 경로를 자동으로 찾아 `PATH`에 포함하므로, `nvm` 환경에서도 별도 셸 래퍼 없이 실행됩니다.

---

## 독립 실행파일 빌드 방법 (PyInstaller)

다른 폴더로 바이너리만 옮겨서 실행하고 싶다면 `PyInstaller`로 빌드할 수 있습니다.

> **주의**: 빌드된 실행파일도 실행 시점에 시스템의 `agent-device` 및 `adb` CLI를 호출하므로, 실행하는 PC에 `agent-device`와 `adb`가 설치되어 있어야 합니다.

### 1. PyInstaller 설치
```bash
# 가상환경 또는 pip / uv 사용
pip install pyinstaller
# 또는 uv 사용 시
uv tool install pyinstaller
```

### 2. Linux 빌드 (폴더형 `--onedir` 권장 / 단일 파일 `--onefile`)
```bash
# 폴더형 (dist/phone-remote/phone-remote)
pyinstaller --noconsole --onedir \
  --name phone-remote \
  --icon phone-remote.svg \
  --add-data "presets.json:." \
  app.py

# 단일 파일 (dist/phone-remote)
pyinstaller --noconsole --onefile \
  --name phone-remote \
  --icon phone-remote.svg \
  --add-data "presets.json:." \
  app.py
```

### 3. Windows 빌드 (`.exe`)
PyInstaller는 크로스 컴파일을 지원하지 않으므로 Windows PC(PowerShell)에서 직접 빌드합니다.  
Windows GUI 앱 실행 시 백그라운드 `adb`/`agent-device` 호출에서 콘솔 창이 깜빡이지 않도록 `CREATE_NO_WINDOW`가 자동 적용됩니다.

```powershell
# 1) Windows 필수 도구 설치 (Node.js, Python, Android Platform Tools 설치 후)
pip install PyQt6 pyinstaller
npm install -g agent-device

# 2) 폴더형 빌드 (권장: dist\phone-remote\phone-remote.exe)
pyinstaller --noconsole --onedir --name phone-remote --add-data "presets.json;." app.py

# 또는 단일 파일 빌드 (dist\phone-remote.exe)
pyinstaller --noconsole --onefile --name phone-remote --add-data "presets.json;." app.py
```

> **팁**: 빌드된 실행파일(`phone-remote` / `phone-remote.exe`)과 같은 폴더에 `presets.json`을 두면 번들 내부 설정보다 외부 `presets.json`을 우선 읽어 바로 커스터마이징할 수 있습니다.

### 4. GitHub Actions 자동 빌드 (Windows / Linux)
[`.github/workflows/build.yml`](.github/workflows/build.yml)이 설정되어 있어 직접 빌드하지 않아도 실행파일을 받을 수 있습니다.
- **`main` 푸시 / 수동 실행 (`Actions` 탭)**: 테스트 통과 후 `phone-remote-windows-x64.zip`과 `phone-remote-linux-x64.tar.gz` 아티팩트 자동 생성
- **버전 태그(`v*`) 푸시**: `git tag v1.0.0 && git push origin v1.0.0` 실행 시 GitHub **Releases** 페이지에 Windows·Linux 압축 파일 자동 업로드

---

## 커스터마이징 (`presets.json`)

`presets.json`을 수정해 빠른 앱 실행 버튼과 스와이프 좌표를 폰 해상도에 맞게 바꿀 수 있습니다.

```json
{
  "apps": [
    {
      "label": "YouTube",
      "package": "app.morphe.android.youtube"
    },
    {
      "label": "YT Music",
      "package": "app.morphe.android.apps.youtube.music"
    },
    {
      "label": "계산기",
      "package": "com.sec.android.app.popupcalculator"
    }
  ],
  "tap_center": [540, 1109],
  "swipes": {
    "up": [540, 1600, 540, 500],
    "down": [540, 600, 540, 1650],
    "left": [850, 1170, 230, 1170],
    "right": [230, 1170, 850, 1170]
  }
}
```

- `apps`: 위젯 하단 "빠른 앱 실행" 버튼 목록 (`package`는 `agent-device apps --platform android --serial <serial>`로 확인 가능)
- `tap_center`: `[x, y]` 중앙 `● 탭` 버튼 좌표
- `swipes`: `[x1, y1, x2, y2]` 각 방향 스와이프 시작·끝 좌표 (기본값은 `1080x2340` 세로 화면 기준)
