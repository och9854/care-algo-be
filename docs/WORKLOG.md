# BE Worklog

## 2026-04-02
- 활동 도메인 추가: `activity_events`, `current_subscription_snapshots`
- 유튜브 동기화 시 스냅샷 diff 기반 구독 추가/취소 이벤트 기록
- 활동 조회 API 추가: `GET /children/{child_id}/activities`
- YouTube activities API에서 좋아요/댓글 이벤트 매핑

### 정책
- 첫 동기화는 baseline으로 처리(이벤트 미생성)
- 이후 동기화부터 구독 추가/취소 이벤트 생성

### 테스트
- 서비스 유닛 테스트 추가
  - 구독 diff 계산
  - RFC3339 파싱
  - YouTube 활동 매핑

### 다음 TODO
1. 구독 이벤트 중복 방지 강화
2. 댓글 이벤트 매핑 필드 확장
3. 보호자 초대 모델/권한 라우팅 추가

## 2026-04-02 (추가)
- 보호자 도메인 모델 추가
  - `child_guardians`
  - `guardian_invites`
- 보호자 초대 API 추가
  - `POST /children/{child_id}/guardian-invites`
  - `GET /children/{child_id}/guardian-invites`
  - `POST /children/guardian-invites/accept`
  - `GET /children/{child_id}/guardians`
- 권한 확장
  - 보호자도 자녀 조회/채널/활동 조회 가능
  - 부모만 보호자 초대 생성 가능

## 2026-04-02 (성능개선)
- `GET /children/{child_id}/channels` 성능 개선
  - YouTube 구독 조회 상한 도입: `max_channels` (기본 100, 최대 100)
  - 채널/자녀채널 조회 N+1 제거(배치 조회로 전환)
  - 결과 순서 안정화(유튜브 응답 순서 유지)
- 정확성 보정
  - 상한으로 잘린(partial) 데이터에서는 구독 추가/취소 delta 이벤트 생성 비활성화

## 2026-04-02 (동기화 정책)
- `GET /children/{child_id}/channels`에 `force_sync` 쿼리 추가
- 기본 정책: 최근 동기화가 5분 이내면 DB 캐시 반환
- `force_sync=true`일 때만 YouTube API 강제 호출
- DB 캐시 조회용 쿼리 경로 추가(`_load_channels_from_db`)

## 2026-04-02 (채널 응답 확장)
- 채널 응답에 필드 추가
  - `subscribed_at`, `channel_url`, `category`
- 카테고리 v1 룰 기반 분류 도입(title/description 키워드)
- 정렬 기준 고정: 최신 구독순(subscribed_at desc)

## 2026-04-02 (상태 관리 API 확장)
- 일괄 상태 변경 API 추가
  - `POST /children/{child_id}/channels/status/bulk`
- 채널 카테고리 추론 로직 확장 테스트 추가

## 2026-04-02 (YouTube 구독해지 연동)
- OAuth scope 확장: `youtube.force-ssl` 추가
- `child_channels.youtube_subscription_id` 저장/업데이트
- 차단+구독해지 API 추가
  - `POST /children/{child_id}/channels/{channel_id}/block-and-unsubscribe`
- 권한 부족 시 재연결 안내 에러 반환

## 2026-04-02 (자녀 삭제 API)
- `DELETE /children/{child_id}` 추가(부모만 가능)
- 자녀 삭제 시 하위 데이터 정리
  - activity_events
  - current_subscription_snapshots
  - child_channels
  - youtube_connections
  - child_guardians
  - guardian_invites

## 2026-04-02 (차단/해지 표시 디버깅)
- 캐시 조회 경로를 `child_channels` 기반에서 `current_subscription_snapshots` 기반으로 수정
- 차단+구독해지 API 개선
  - subscription id 없을 때 채널 id로 재조회
  - delete 404 시 최신 subscription id 재조회 후 재시도
  - 성공 처리 시 snapshot 즉시 제거로 UI stale 방지

## 2026-04-03 (세션 메모리)
- 채널 조회 모델 확장
  - 전체 조회 API 추가/사용 고도화: `GET /children/{child_id}/all-channels`
  - 응답 필드 확장: `current_subscribed`, `created_at`, `views`, `country`, `kids`
- 메타데이터 enrichment 추가
  - YouTube Channels API(`part=snippet,statistics,status`)로 채널 메타 수집
  - 배치 처리(최대 50개/chunk) 및 TTL 기반 갱신(`CHANNEL_META_TTL_HOURS`)
  - DB 저장 필드: `channels.view_count/country/kids/meta_fetched_at`
- 핵심 버그 수정(메타 비노출 원인)
  - 증상: `all-channels?include_meta=true` 시 500
  - 원인: `view_count` integer overflow
  - 조치:
    - ORM `view_count`를 `BigInteger`로 명시
    - DB 컬럼을 `BIGINT`로 보정(`ALTER COLUMN ... TYPE BIGINT`)
- 동기화 상한 재조정
  - `GET /channels`의 `max_channels` 기본/최대를 `100 -> 300`으로 상향
  - FE와 맞춰 `현재 구독` 수치 괴리 완화
- 정책/구독 정합성 흐름 정리
  - block+unsubscribe 성공 시 snapshot 제거
  - 이후 `force_sync`와 정책 목록 재조회로 화면 정합성 유지
- 로컬 산출물 정리
  - `.omc/` 경로 git 추적 제외(.gitignore)
  - 기존 추적된 `.omc` 세션 파일 제거

### 엔지니어링 메모
- `Activity.subscription_added`의 `occurred_at`은 현재 `감지 시각`이다.
- YouTube `snippet.publishedAt`는 현재 구독일(`child_channels.subscribed_at`)로 저장하지만,
  Activity 이벤트 시간과는 분리되어 있다.
- 따라서 "실제 구독 시각"을 Activity에 표시하려면 모델/응답 스키마 분리 설계가 필요하다.

### 일반화 원칙 메모
- 하드코딩 룰(키워드 매핑 등)만으로 문제를 닫지 않는다.
- 우선순위:
  1. API가 제공하는 공식 메타 필드 활용
  2. 정규화된 DB 스키마/버전 가능한 정책 테이블 활용
  3. 룰 기반은 fallback으로 두고 지속적으로 교체 가능한 구조 유지
