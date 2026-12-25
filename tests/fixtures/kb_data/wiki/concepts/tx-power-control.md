---
title: 송신 전력 제어
sources:
  - hld-srs-data/feat-a-hld.md
---

송신 전력 제어의 개요이다.

## 초기화

NV_FEAT_A_ENABLE 값이 1이면 feat_a_init() 함수가 txPowerCtrl 객체를 만든다.
실패하면 에러 코드 0x1A03 을 남기고 TX_CONFIG_REQ 를 보내지 않는다.

```c
# 이 줄은 코드이며 제목이 아니다
L1_TxConfig(&cfg);
```

## 측정

소모전류 측정 방법을 설명한다.

## Sources

- hld-srs-data/feat-a-hld.md SOURCES_ONLY_ID
