# GTK 아침뉴스

매일 아침 국내·해외 주요 뉴스와 날씨 예보를 음성(TTS)과 함께 한눈에 보는 웹 브리핑 앱입니다.

## 구성
- **국내신문** 6건 (분야별 필터) — 연합뉴스 RSS (실패 시 SBS·경향신문 RSS로 대체)
- **해외신문** 8건 (`전체` · `BBC` · `NYT` · `WSJ` · `FT` 필터) — 각 언론사 공식 RSS 2건씩
- **날씨** 서울 답십리동 현재 날씨·시간대별 예보·10일 예보·미세먼지 — [Open-Meteo](https://open-meteo.com/) 무료 API (CC BY 4.0)
- **음성 브리핑** 날씨 예보 MP3 · 뉴스 전체 요약 MP3 · 기사별 TTS 읽기 (`0.8x / 1.0x / 1.25x / 1.5x` 배속 지원)
- 따뜻한 종이 톤 배경 · 글자 크기 조절 (`가 보통 / 크게 / 특대`)

## 배포 주소
`https://sdong123.github.io/gtk-morning-news/`

## 자동 업데이트 (GitHub Actions)

`.github/workflows/update-news.yml`이 **매일 22:15 UTC = 한국시간(KST) 오전 07:15**에 실행되어
GitHub만으로 (피클·PC 없이) 아래를 자동으로 갱신합니다.

1. `python scripts/update_news.py` 실행
   - Open-Meteo에서 날씨·대기질을 받아옵니다 (API 키 불필요).
   - 연합뉴스·BBC·NYT·WSJ·FT 공개 RSS에서 기사를 골라옵니다 (피드 하나가 실패해도 계속 진행).
   - `edge-tts`(무료, API 키 불필요)로 `weather-briefing.mp3`, `news-briefing.mp3`를 새로 만듭니다.
   - `index.html`의 `AUTO:...` 마커 사이 값을 새 데이터로 바꿉니다 (디자인·기능은 그대로).
2. `index.html`, `news-briefing.mp3`, `weather-briefing.mp3` 중 바뀐 파일만 커밋·푸시합니다.

- 바로 갱신하고 싶을 때: 저장소 → **Actions** 탭 → **Update GTK Morning News** → **Run workflow**.
- GitHub Actions의 예약 실행은 서버 부하에 따라 몇 분~십몇 분 늦게 시작될 수 있습니다.
- `index.html`의 `<!-- AUTO:..._START -->` / `<!-- AUTO:..._END -->`(스크립트에서는 `// AUTO:..._START`) 주석은
  자동 갱신용 표시이므로 지우지 마세요.

### 로컬에서 직접 실행해 보기

```bash
pip install edge-tts requests
python scripts/update_news.py --dry-run   # 조회만 하고 파일은 쓰지 않음
python scripts/update_news.py             # 실제 갱신 (음성 포함)
python scripts/update_news.py --skip-tts  # 기존 MP3는 그대로 두고 HTML만 갱신
```

- Python 3.11 이상.
- `edge-tts` 목소리는 `ko-KR-SunHiNeural` 기본값을 사용합니다.
- 음성 합성이 3번 모두 실패하거나 날씨 API가 실패하면 그 실행은 실패로 끝나고 파일은 그대로 둡니다.
  Actions에서 **Run workflow**로 다시 돌리면 됩니다.

## 파일 구성

```
gtk-morning-news-pages/          ← 저장소 루트
├─ index.html                    앱 화면 (자동 갱신 마커 포함)
├─ news-briefing.mp3             뉴스 전체 요약 음성
├─ weather-briefing.mp3          날씨 예보 음성
├─ scripts/update_news.py        날씨·뉴스·음성·index.html 자동 갱신 스크립트
├─ .github/workflows/update-news.yml   매일 07:15 KST 자동 실행 + 수동 실행
└─ README.md
```
