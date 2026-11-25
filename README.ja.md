# Meshtastic MUI オフライン PMTiles ビルダー（汎用ガイド）

**Meshtastic `device-ui` (MUI) v2.8.1 以降**および **LilyGo T-Deck / T-Deck Plus**（`320×240` RGB565 液晶・`256×256 @1x` 8bit パレット PNG）向けの高視認性・完全オフライン **ラスター PNG PMTiles v3** を生成するツールキットです。

お手持ちの OpenMapTiles 系ベクター `.pmtiles` から、レンダリング中の外部 HTTP 通信を一切行わずに、任意エリア・任意ズーム階層のオフライン地図アーカイブを構築します。

- English guide: [`README.md`](README.md)
- AI / LLM エージェント向け手順書 (English): [`AGENTS.md`](AGENTS.md)

---

## 対応デバイス・出力仕様

| 項目 | 仕様 |
| --- | --- |
| 対応ファームウェア | Meshtastic `device-ui` (MUI) **>= v2.8.1**（PR #384 PMTiles 対応版） |
| アーカイブ形式 | **PMTiles v3**（`clustered: true` / `tile_type: png` / `tile_compression: none`） |
| タイル画像形式 | `256×256` px `@1x` / **8bit インデックスカラー PNG**（`bitDepth=8`, `colorType=3`, 64色・ディザなし） |
| microSD フォーマット | **MBR + exFAT**（4 GiB 超のため FAT32 不可） |
| microSD 配置パス | `/maps/<style>/<style>.pmtiles`（例: `/maps/osm/osm.pmtiles`） |

---

## 動作環境・前提ツール

1. **Node.js `v20.x` / `v22.x` / `v24.x`（Node 24 LTS 推奨）**
   - **重要（ABI 制約）:** `@maplibre/maplibre-gl-native@6.4.1` の Windows 向けビルド済みバイナリは **Node 24（ABI 137）まで** です。Node 26 以降ではインストールが失敗します。
   - **Node 24 LTS を推奨する理由:** 標準組み込みの `node:sqlite`（`DatabaseSync`）を利用できるため、C++ ネイティブビルドツール不要で高速な SQLite WAL 書き込みが可能です。
   - *Windows（管理者権限不要）:* 公式 Node 24 LTS の `.zip` 版を `./tools/node24/` に展開し、`.\tools\node24\node.exe` で実行できます。
   - *Linux ヘッドレス環境:* MapLibre Native は EGL/GL コンテキスト（`libgl1`, `libegl1`, `libglfw3`, `libuv1` 等）を必要とします。GUI のないサーバーでは `xvfb-run -a` 経由で実行してください。
2. **Python 3.10 以降** — 標準ライブラリのみ使用（`pip install` 不要）。
3. **`go-pmtiles` CLI（`pmtiles`）** — [protomaps/go-pmtiles releases](https://github.com/protomaps/go-pmtiles/releases) から入手し、`PATH` に通すか `config.json` の `paths.pmtilesBin` で実行ファイルパスを指定してください。
4. **依存パッケージのインストール:**
   ```bash
   npm install
   ```

---

## ステップ 1 — 規約に準拠したベクターデータ・フォント・スプライトの準備

### A. ベクター `.pmtiles`（OpenMapTiles スキーマ）

標準の [`scripts/build_style.py`](scripts/build_style.py) は **OpenMapTiles** スキーマのレイヤー構成（`road_minor`, `building`, `poi_transit`, `place_city` 等）および **OSM Bright** 互換のベース `style.json` を前提としています。

- **推奨（完全ローカル生成・外部負荷ゼロ）:** [Geofabrik](https://download.geofabrik.de/) 等から地域の `.osm.pbf` を取得し、**[Tilemaker](https://github.com/systemed/tilemaker)** または **[Planetiler](https://github.com/onthemap/planetiler)** でローカルから OpenMapTiles 形式のベクター `.pmtiles` を生成してください。
- **別スキーマ（Protomaps Basemaps 等）を使う場合:** `config.json` の `style.skipBuild` を `true` に設定し、ローカル資産（`local://sprites/sprite`、`local://fonts/{fontstack}/{range}.pbf`、`pmtiles://<sourceName>/{z}/{x}/{y}.pbf`）を参照する独自のオフライン済みスタイル JSON を `paths.generatedStyle` に指定してください。

### B. スプライト & SDF フォントグリフ（`.pbf`）

レンダリングは **100% 完全オフライン**（`http://`/`https://` 通信は拒否）で行います。事前に以下を用意してください:
- `./assets/sprites/sprite.json` および `sprite.png`
- `./assets/fonts/<フォント名>/<start>-<end>.pbf`（`Noto Sans Regular`、`Noto Sans Bold` 等）

入手方法（規約準拠の推奨手順）:
1. **最も推奨（オープンライセンス資産からローカル生成）:**
   - スプライト: [openmaptiles/osm-bright-gl-style](https://github.com/openmaptiles/osm-bright-gl-style)（`BSD-3-Clause`）から取得。
   - SDF グリフ `.pbf`: `SIL OFL-1.1` の **Noto Sans / Noto Sans JP / Noto Sans CJK**（TTF/OTF）から `build_pbf_glyphs` や `font-maker` 等を用いてローカル生成。
2. **許可されたサーバーから 1 度だけローカルキャッシュする場合（`scripts/fetch_assets.py`）:**
   - 自社・自前ミラー等、利用規約上許可されたエンドポイントがある場合に限り、`config.json` の `assets.spriteBaseUrl` / `assets.fontBaseUrl` と `assets.scripts`（日本語含む場合は `["latin", "cjk"]`）を設定します。
   - `fetch_assets.py` は同時接続数を `1〜4` に制限しリクエスト間隔を空け、ローカル永続キャッシュにより再実行時の再取得を防ぎます。
   - **重要（禁止事項）:** ボランティア運営の公開タイルサーバー（例: OpenStreetMap Foundation Japan の `tile.openstreetmap.jp`）に対し、規約（[利用規約](https://openstreetmap.jp/terms_and_privacy)・[OSM Wiki](https://wiki.openstreetmap.org/wiki/JA:Japan/OSMFJ_Tileserver)）に反する大量アクセスや無断バルクスクレイピングは**絶対に行わないでください**。

---

## ステップ 2 — 対象エリア（AOI）と高ズーム領域（z16–z18）の指定方法

[`config.example.json`](config.example.json)（日本国内向けの参考例は [`config.japan-example.json`](config.japan-example.json)）を `config.json` にコピーし、ご希望の地域に合わせて編集します。

```bash
cp config.example.json config.json
```

Web メルカトルのタイル数はズームが 1 上がるごとに **$4$ 倍** になります。そのため `z16〜z18` の詳細ズームは、広域一括ではなく「自宅・職場・登山ルート・避難経路・主要幹線」などに絞って設定するのが実用上のポイントです。`tiers[].sources[]` では以下の **3 種類の指定方法** を自由に組み合わせられます。

### 指定方法 1: バウンディングボックス（`bbox`）

四角形の範囲指定です。国全体の低ズーム（`z0〜z11`）や、狭い特定市街地のスポット指定に適しています。

```json
{
  "type": "bbox",
  "bbox": [139.70, 35.64, 139.80, 35.72],
  "minZoom": 16,
  "maxZoom": 18,
  "margin": 0
}
```

- **座標順序は必ず `[最小経度 minLon, 最小緯度 minLat, 最大経度 maxLon, 最大緯度 maxLat]`（経度が先、緯度が後）** です。逆（緯度・経度）にしないようご注意ください。
- 数値は [geojson.io](https://geojson.io/) や [bboxfinder.com](https://bboxfinder.com/) で領域を囲むと簡単に取得できます。

### 指定方法 2: 任意の GeoJSON ポリゴン（`geojson`）

海・山間部・他自治体を無駄に含めず、路線沿いや任意形状のエリアだけを `z16〜z18` 化したい場合に最適です。

1. [geojson.io](https://geojson.io/) 上で多角形を描画して GeoJSON 保存するか、自治体の境界データをダウンロードして `./data/` に保存します。
2. `config.json` でパスと（必要に応じて）プロパティフィルタを指定します:

```json
{
  "type": "geojson",
  "path": "./data/my_focus_area.geojson",
  "filter": {
    "property": "name",
    "values": ["Target Area A"]
  },
  "zooms": [17, 18],
  "margin": 1
}
```

- `filter` を省略すると GeoJSON 内の全 `Polygon`/`MultiPolygon` が対象になります。全プロパティ値横断検索用の `"anyPropertyValues": [...]` も利用可能です。
- `margin: 1` を付けるとポリゴン外周の周囲 1 タイル（`3×3`）を追加し、ズーム境界での途切れを防ぎます。

### 指定方法 3: 日本向け自治体指定ヘルパー（`jp_n03`）

日本国内で都道府県・市区町村単位の精密な範囲を切り出す場合、国土数値情報（N03）の簡素化ポリゴンを利用できます（元データ: 国土交通省「国土数値情報（行政区域データ N03）」、再配布: `smartnews-smri/japan-topography` MIT）。

```json
{
  "type": "jp_n03",
  "prefectures": [13, 14],
  "municipalityCodes": ["13101", "13104"],
  "zooms": [18],
  "margin": 0
}
```

- `"prefectures"`: 全都道府県なら `"all"`、個別指定なら JIS 都道府県コードの配列（例: `1`=北海道、`13`=東京都、`27`=大阪府、`47`=沖縄県）。
- `"municipalityCodes"`: 5 桁の全国地方公共団体コード（GeoJSON の `N03_007` 属性）配列。指定した市区町村のみ抽出します。
- `"municipalityNames"`: 市区町村名（例: `"千代田区"`）での抽出も可能です（コードと併用または単体使用）。両方省略すると指定都道府県全体が対象になります。

### 重複自動排除と SD カード容量の上限管理

- **ティア間の重複自動排除（Disjoint 保証）:** `pmtiles merge` は同一 `(z, x, y)` 座標の重複があるとエラー終了します。[`prepare_tiles.py`](scripts/prepare_tiles.py) は `config.tiers[]` の上から順にタイルを割り当て、既出タイルを後続ティアから自動で差し引くため重複は一切起きません。
- **容量の目安:** 64 色パレット PNG（ディザなし）での 1 タイル平均は **約 2〜6 KB** です（地方・海上寄り `2.5〜3.5 KB`、密集都市部 `5〜8 KB`）。PMTiles 内の重複タイル圧縮（`dedup`）も効くため、**100 万タイルあたり約 2.5〜4.5 GiB** が目安となります。
- **予算ガード（`budget.maxMergedGiB`）:** `optional: false` のティアは必須、`optional: true` のティアは優先度順（`priority` の小さい順）に組み込まれ、合計サイズが `maxMergedGiB`（既定 `27.5 GiB` = 32 GB microSD の安全上限）を超えそうな任意ティアは最終マージから自動除外されます（個別の `.pmtiles` 自体は `output/tiers/` に保持されます）。

---

## ステップ 3 — 実行・サンプル確認・T-Deck への配置

いきなり広域を全レンダリングせず、まず `--dry-run` と最小ティア 1 つで表示・クレジット・容量を確認することを強く推奨します。

```bash
# 1. ローカルのアセット（スプライト・フォント）確認（設定時のみ取得）
python ./scripts/fetch_assets.py --config ./config.json

# 2. タイル数の事前見積もりとサンプル座標のカバレッジ確認（ファイル出力なし）
python ./scripts/prepare_tiles.py --config ./config.json --dry-run --strict-samples

# 3. オフライン用スタイル JSON 生成 & 各ティアのタイル座標リスト出力
python ./scripts/build_style.py --config ./config.json
python ./scripts/prepare_tiles.py --config ./config.json --strict-samples

# 4. 最小・高ズームの 1 ティアだけ先行レンダリングしてサンプル画像を確認
node ./scripts/run_pipeline.mjs --config ./config.json --only 04_hotspot_z18 --workers 4
node ./scripts/extract_samples.mjs --config ./config.json --pmtiles ./output/tiers/04_hotspot_z18.pmtiles --stitch-2x2 "check:LON,LAT,18"

# 5. ./output/samples/*.png で文字視認性・境界つなぎ目・右下 © OpenStreetMap contributors 表示を確認後、全体ビルドを実行
#    （完了済みティアは自動スキップされ、Ctrl-C で中断しても同じコマンドで続きから再開可能）
node ./scripts/run_pipeline.mjs --config ./config.json --workers 6

# 6. 最終アーカイブの検証とサンプル再抽出
node ./scripts/extract_samples.mjs --config ./config.json
pmtiles verify ./output/map.pmtiles
pmtiles show ./output/map.pmtiles
```

### 中断再開と一部やり直し

- **途中から再開:** `--reset` を付けずに `run_pipeline.mjs` を再実行します。作業中だった SQLite MBTiles の既存行はスキップされ、`pmtiles verify` 済みのティアもスキップされます。
- **特定ティアだけ再生成:** `config.json` 変更後、`prepare_tiles.py` を再実行し、`--only <ティア名> --reset` でそのティアだけ再描画した後、`node ./scripts/run_pipeline.mjs --config ./config.json --merge-only` で高速再結合できます。

### T-Deck Plus（Meshtastic MUI）への配置

1. microSD カードを **MBR + exFAT** でフォーマットします。
2. SD カード上に `/maps/osm/` フォルダを作成し、生成した `map.pmtiles` を `/maps/osm/osm.pmtiles` としてコピーします（パス規約 `/maps/<style>/<style>.pmtiles`）。
3. **Meshtastic `device-ui` (MUI) >= v2.8.1** の本体に挿入して地図画面を表示します。

---

## データソース利用規約・クレジット表記・ライセンス

1. **OpenStreetMap データ（ODbL 1.0）:**
   - OpenStreetMap データを元に生成されたラスター地図（PNG タイル）およびそれを格納した PMTiles は、ODbL 1.0 上の **Produced Work（生成成果物）** に該当し、利用・配布にあたって権利表記が必須です。
   - Meshtastic MUI のような組込地図ビューアは HTML フッター等のクレジット表示領域を持たないため、本ツールは既定で以下の両方を出力します（OSM 由来データを使う限り無効化しないでください）:
     - **タイル画像内焼き込みクレジット:** `attribution.bakedText`（`© OpenStreetMap contributors` を全タイル右下へ描画）
     - **PMTiles メタデータ:** `attribution.metadataHtml`（`https://www.openstreetmap.org/copyright` リンク付き HTML）
   - ラスター画像ではなく元のベクターデータベース抽出物自体を再配布する場合は、ODbL 1.0 の Share-Alike 条項が適用されます。
2. **ボランティア運営タイル／アセットサーバー（OSMFJ `tile.openstreetmap.jp` 等）の規約遵守:**
   - `tile.openstreetmap.jp` などのコミュニティ運営サーバーは寄付やボランティア基盤で稼働しており、過度なアクセスや一括スクレイピングは利用規約（[OSMFJ 利用規約](https://openstreetmap.jp/terms_and_privacy) / [OSM Wiki](https://wiki.openstreetmap.org/wiki/JA:Japan/OSMFJ_Tileserver)）で禁じられています。本レンダラーはレンダリング中の HTTP 接続を一切許可しません。
3. **国土交通省「国土数値情報（行政区域データ N03）」（`jp_n03` 利用時）:**
   - `jp_n03` ソースが参照するポリゴンは、**国土交通省「国土数値情報（行政区域データ N03）」** を元に、`smartnews-smri/japan-topography`（**MIT License**）で変換・公開されているデータです。境界データや派生物を引用・公開する際は、原典（例: `出典：国土交通省「国土数値情報（行政区域データ）」`）の明記が必要です。
4. **ソフトウェアおよびフォントのライセンス:**
   - `dist/` スクリプト群: **MIT License**
   - `@maplibre/maplibre-gl-native`: **BSD-2-Clause**
   - `pmtiles` JS / `go-pmtiles`: **BSD-3-Clause**
   - `sharp`: **Apache-2.0**（配布されているビルド済みネイティブモジュールには `libvips` **LGPL-3.0-or-later** および減色ライブラリ `libimagequant` **GPL-3.0-or-later** が同梱されているため、バイナリ一式を再配布する場合は GPL 条項にご留意ください）
   - Noto Sans / Noto Sans JP フォント: **SIL Open Font License 1.1（`OFL-1.1`）**
   - OSM Bright スタイル・スプライト派生元: **BSD-3-Clause**
   - Meshtastic `device-ui`: **GPL-3.0**
