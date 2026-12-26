#!/bin/sh
# Downloads Binance public 1-minute klines (BTC/ETH/BNB/EUR vs USDT, 2021-01..2025-10) into $DATA_DIR (default /tmp/data).
D=${DATA_DIR:-/tmp/data}; mkdir -p "$D"; cd "$D" || exit 1
B=https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/spot/monthly/klines
for s in BTCUSDT ETHUSDT EURUSDT BNBUSDT; do for y in 2021 2022 2023 2024 2025; do for m in 01 02 03 04 05 06 07 08 09 10 11 12; do
 [ "$y" = 2025 ] && [ "$m" -gt 10 ] && continue; echo "$B/$s/1m/$s-1m-$y-$m.zip"; done; done; done |
 xargs -P 8 -n1 sh -c 'f=$(basename $0); curl -s -m 60 -f -o $f $0 || rm -f $f'
for z in *.zip; do unzip -oq "$z"; done; rm -f *.zip
