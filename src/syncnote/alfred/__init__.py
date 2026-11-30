"""Alfred 카메라를 '독립 채널'로 다루는 별도 파이프라인.

강의 녹화(recorder/* · cli record *)와 **완전히 분리**되어 있습니다. 공유하는 것은
저수준 라이브러리(release 업로더·stream 중계 엔진·ffmpeg 유틸)뿐이고, 강의 녹화의
흐름·락·메타는 건드리지 않습니다. 목적:

  - 녹화·업로드 : Alfred 뷰어(브라우저 창/화면 영역) + VB-CABLE 오디오를 PC 에서
                  gdigrab + dshow 로 잡아 조각 파일로 저장하고, 전용 릴리스 태그
                  (alfred-YYYY-MM-DD)로 올립니다.
  - 중계        : 같은 오디오를 icecast 의 **다른 mount**(/alfred)로 따로 송출합니다.

전부 PC 에서 돕니다 — 휴대폰(A21s)은 하던 Alfred 스트리밍 그대로, 추가 부하 0.
강의 녹화와 별도 락(alfred.lock)이라 동시에 돌 수 있습니다.

실행 전 준비(운영자):
  1. PC 에서 Alfred 라이브 뷰를 재생(웹 뷰어 또는 에뮬레이터) — 창 제목을 alfred.window_title 에.
  2. VB-CABLE(또는 VoiceMeeter) 설치 후 뷰어 소리 출력을 CABLE Input 으로,
     그 'CABLE Output' 장치 이름을 alfred.audio_device 에.
  3. 중계를 쓰면 icecast 서버(강의 중계와 같은 서버, mount 만 /alfred)를.
"""
