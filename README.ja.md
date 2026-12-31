# py.hocon — Python 向け HOCON パーサー

[![PyPI](https://img.shields.io/pypi/v/hocon-parser.svg)](https://pypi.org/project/hocon-parser/)
[![Python](https://img.shields.io/pypi/pyversions/hocon-parser.svg)](https://pypi.org/project/hocon-parser/)
[![CI](https://github.com/o3co/py.hocon/actions/workflows/test.yml/badge.svg)](https://github.com/o3co/py.hocon/actions/workflows/test.yml)
[![codecov](https://codecov.io/gh/o3co/py.hocon/branch/main/graph/badge.svg)](https://codecov.io/gh/o3co/py.hocon)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Spec conformance](https://img.shields.io/badge/spec%20corpus-100%25-brightgreen.svg)](docs/spec-compliance.md)

[Lightbend HOCON 仕様](https://github.com/lightbend/config/blob/main/HOCON.md)準拠の
Python パーサー。手書きの字句解析器・再帰下降パーサー・型付き `Config` API を備え、
外部 runtime 依存ゼロ (pure stdlib)、Python 3.11+、型付き (`py.typed`)。現在の準拠率は
[仕様準拠](#仕様準拠) を参照。

> **[Claude](https://claude.ai/)（Anthropic）による実装** — Claude Code を用いて
> 設計・実装され、sibling の [ts.hocon](https://github.com/o3co/ts.hocon) から移植されました。

**ドキュメント:** [o3co.github.io/hocon](https://o3co.github.io/hocon/) — 4 実装・hocon2 CLI・共通の準拠コーパスをまとめた横断ハブです。

[English](README.md)

> **ライブラリの立場** — py.hocon は HOCON 設定ローダーです。`.conf` 設定ファイルを
> 読み込み、`Config` API (`get_string` / `get_number` / `get_boolean` /
> `get_duration` / `get_bytes` / `get_period` / `to_object`) 経由で型付き
> アクセスを提供します。
> 低レベルなパーサー API ではなく、`hocon._internal` 配下の内部型は minor version 間で
> 変更されることがあります。
>
> **クロス言語準拠** — 本実装は [o3co/xx.hocon](https://github.com/o3co/xx.hocon) の
> 共有 expected-JSON フィクスチャに対して、[ts.hocon](https://github.com/o3co/ts.hocon) /
> [go.hocon](https://github.com/o3co/go.hocon) / [rs.hocon](https://github.com/o3co/rs.hocon)
> と共にテストされ、4 実装すべてが同一の Lightbend HOCON 仕様を満たすことを保証します。

---

## クイックスタート

### 1. インストール

```sh
pip install hocon-parser
```

import 名は `hocon` です:

```python
import hocon
```

### 2. 使い方

```python
import hocon

cfg = hocon.parse("""
    server {
        host = "localhost"
        port = 8080
    }
    database {
        url = "jdbc:postgresql://localhost/mydb"
        pool-size = 10
    }
""")

cfg.get_string("server.host")   # "localhost"
cfg.get_int("server.port")      # 8080
cfg.has("server.host")          # True

# Config は Mapping — dict スタイルのアクセスがそのまま使える
cfg["server.host"]              # "localhost"
cfg["database"]                 # {"url": ..., "pool-size": 10}
cfg.get("server.timeout", 30)   # 30 (不在パスの default)
"server.port" in cfg            # True
dict(cfg)                       # config 全体の素の nested dict
```

自分の型へ直接 decode することもできます:

```python
from dataclasses import dataclass

@dataclass
class Database:
    url: str
    pool_size: int   # ← `pool-size` にマッチ

db = cfg.decode(Database, path="database")
db.pool_size                    # 10、静的に型が付く
```

## なぜ HOCON？

| | `.env` | JSON | YAML | HOCON |
|---|---|---|---|---|
| コメント | No | No | Yes | Yes |
| ネスト | No | Yes | Yes | Yes |
| 参照 / 置換 | No | No | No | Yes (`${var}`) |
| ファイル取り込み | No | No | No | Yes (`include`) |
| オブジェクトマージ | No | No | Anchors (脆弱) | Yes (deep merge) |
| オプショナル値 | No | No | No | Yes (`${?var}`) |
| 末尾カンマ | N/A | No | N/A | Yes |
| 非クォート文字列 | Yes | No | Yes | Yes |

HOCON は単なるシリアライズ形式ではなく **設定注入言語** です。JSON・YAML・TOML は
データ構造を記述し、ファイルの重ね合わせ・環境変数・参照解決をアプリ側 (Pydantic /
attrs 等) に委ねます。HOCON はそれらを仕様に組み込んでおり、プログラムが設定を読む
時点で fallback ファイルはマージ済み、`${VAR}` 参照は単一の合成オブジェクトへ解決済み
です。「この層にこの値はあるか？」という条件分岐が形式の境界で消えます。

加えて HOCON は YAML の可読性と JSON の構造を兼ね備え、フラットな key-value を超える
設定に適します。

## 設定を module の中に閉じ込める

大きなコードベースでは、設定が漏れ出しがちです。全チームが編集する 1 つの巨大なファイル、各サービスにコピーされた default、互いのキーを読み合う module。HOCON なら、各 module はコードと同じように自分の設定を持てます。

- **各 module は自分の名前空間を持ち、default を同梱する。** `auth` module は `auth { … }` をコードの隣に置き、すべての default を埋めておく。アプリは default をコピーせず、`include` 1 行で取り込む。
- **アプリは違うところだけを上書きする。** 後の層は前の層に deep merge されるので、アプリが書くのはブロック全体ではなく 2 つのキーだけ。
- **各 module は自分の subtree だけを、自分の schema で読む。** module は `auth` を要求し、自分で定義した schema で検証する。その section の形が module の契約で、ファイルのほかの部分は module からは見えない。
- **module 間の配線はアプリに置く。** module は自分が読むキー (`auth.db`) を宣言するだけで、アプリが与えるべきものには default を置かない。アプリがそれを共有の値につなぐ (`auth.db = ${shared.db}`)。module は互いのキーもアプリのキーも参照しないので、依存は一方向になる。

```hocon
# auth/reference.conf: auth package に同梱し、auth チームが持つ
auth {
  session { lifetime = 30m, max-body = 64KiB }
  # db: default なし。auth.db はアプリが与える
}
```

```hocon
# application.conf: アプリが持つ
include package("github.com/acme/auth", "reference.conf")

shared.db { host = db.internal, port = 5432 }
auth.db = ${shared.db}       # 配線はアプリに置く
auth.session.lifetime = 2h   # 違うところだけ上書き。残りは module の default のまま
```

```python
# auth module の中
from dataclasses import dataclass
from typing import Annotated

import hocon


@dataclass
class Session:
    lifetime: Annotated[int, hocon.Duration("s")]  # "2h" → 7200
    max_body: Annotated[int, hocon.Bytes()]        # "64KiB" → 65536


@dataclass
class Db:
    host: str
    port: int


@dataclass
class Auth:
    session: Session
    db: Db  # default なし: auth.db はアプリが与える


def load_auth(config: hocon.Config) -> Auth:
    return config.decode(Auth, "auth")  # 自分の subtree だけを読む
```

dataclass のフィールドは kebab-case のキーに一致し (`max_body` は `max-body` を読む)、単位 marker は `2h` や `64KiB` を getter と同じ規則で読みます。アプリが `auth.db` を与えなければ、decode は `ConfigError: missing required field at auth.db` で失敗します。

`include package(...)` は HOCON.md の一部ではなく、o3co の実装で共有している規約 ([E11](https://github.com/o3co/xx.hocon/blob/main/docs/extra-spec-conventions.md#e11)) で、`include classpath(...)` の非 JVM 版にあたります。アプリにファイルの置き場所を知らせずに module が default を公開する仕組みです。py.hocon は package をファイルシステムの規約 `<base>/<id>/<file>` で探します。`<base>` は `resolve_from` (ディレクトリ 1 つかそのリスト)、`base_dir`、include 元ファイルのディレクトリ、カレントディレクトリのうち、最初に当てはまるものです。独自の `package_resolver` を使うこともできます ([パース関数](#パース関数) と [既知の制限](#既知の制限) を参照)。JVM では、Lightbend の `reference.conf` の慣習が同じ役割を果たします。

## 機能

- 完全な HOCON パース: オブジェクト・配列・スカラー・置換 (`${path}` / `${?path}`)
- 自己参照置換 (`path = ${path}":/extra"`)、循環検出付き
- 重複キーの deep-merge (後勝ち)
- `+=` 追記演算子
- `include`: `include "file.conf"` / `include file("...")` /
  `include package("id", "file")` / `include required(...)`
- トリプルクォート文字列 (`"""..."""`)
- Duration / period / byte-size パース (`get_duration()` / `get_period()` /
  `get_bytes()`)
- 環境変数置換 (`${HOME}`) と env-var list 展開 (`${NAME[]}` → `NAME_0`, `NAME_1`, …)
- 数値キーオブジェクト → 配列変換
- `.properties` include
- 遅延解決ライフサイクル: `parse(..., resolve_substitutions=False)` →
  `with_fallback` → `resolve()` (Lightbend の `parseString` / `withFallback` /
  `resolve()` API)
- `Config` は `collections.abc.Mapping`: `cfg[path]`、`path in cfg`、
  `cfg.get(path, default)`、イテレーション、`len`、`dict(cfg)`、`**cfg`
- 型付き decode: `cfg.decode(MyDataclass)` — dataclass の再帰構築
  (kebab-case / camelCase のキーマッチ、default、`Optional`、`list[T]` /
  `dict[str, T]`、`timedelta` duration、`Enum`、`Annotated[int, hocon.Bytes()]`
  marker による byte サイズ / duration / period) と Pydantic v2 への
  `model_validate` 委譲
- HOCON emitter: `cfg.render_hocon()` は解決済みの config を HOCON テキストに戻し、
  round-trip を保証します (出力をパースし直すと値ツリーが再現される)
- 外部 runtime 依存ゼロ (pure stdlib)、型付き (`py.typed`)

## API リファレンス

### パース関数

```python
import hocon

hocon.parse(text, *, base_dir=None, env=None, read_file=None,
            resolve_substitutions=True, origin_description=None,
            resolve_from=None, package_resolver=None) -> hocon.Config
hocon.parse_string(text, **opts)   # parse() のエイリアス
hocon.parse_file(path, **opts)     # include はファイルのディレクトリ基準で解決
```

パースオプション (キーワード専用):

| Option | Type | 説明 |
|--------|------|-------------|
| `base_dir` | `str` | `include` 解決の基準ディレクトリ |
| `env` | `dict[str, str]` | 置換用の環境変数 (既定: `os.environ`) |
| `read_file` | `(str) -> str` | カスタムファイルリーダー |
| `resolve_substitutions` | `bool` | パース時に置換を解決 (既定 `True`)。`False` で遅延 `Config` を返す |
| `origin_description` | `str` | エラーメッセージに出す source 名 |
| `resolve_from` / `package_resolver` | — | `include package(...)` の解決を制御 |

### Config メソッド

型付き getter は失敗時に例外を送出します。パスはドット記法で、ドットを含むキーは
クォートセグメントを使います (`config.get_string('"a.b".c')`)。

| メソッド | 返り値 | 例外条件 |
|--------|---------|-----------|
| `get(path, default=None)` | 値 または `default` | 未解決 (`NotResolvedError`) |
| `config[path]` | 値 | 不在なら `KeyError`、未解決なら `NotResolvedError` |
| `get_string(path)` | `str` | 不在・型不一致・未解決 |
| `get_number(path)` | `int \| float` | 不在・非数値・範囲外・未解決 |
| `get_int(path)` | `int` | 不在・非数値・範囲外・未解決 |
| `get_float(path)` | `float` | 不在・非数値・範囲外・未解決 |
| `get_boolean(path)` | `bool` | 不在・型不一致・未解決 |
| `get_duration(path, unit=None)` | `float` | 不在・型不一致・不正な duration・float の範囲外 (E21) |
| `get_bytes(path, unit=None)` | `float` (bytes では `int`) | 不在・型不一致・不正または負の byte size・2^53 bytes 以上 |
| `get_period(path)` | `Period` | 不在・型不一致・不正な period |
| `get_config(path)` | `Config` | 不在・オブジェクトでない・未解決 |
| `get_list(path)` | `list` | 不在・配列でない・未解決 |
| `get_value(path)` | `HoconValue \| None` | サブツリー未解決 |
| `decode(cls, path=None)` | `cls` のインスタンス | パス/フィールド欠落・型不一致・未解決 |
| `has(path)` | `bool` | — |
| `keys()` | `list[str]` | — |
| `with_fallback(fallback)` | `Config` | — |
| `resolve(*, allow_unresolved=False, use_system_environment=True)` | `Config` | 解決不能な置換 (`allow_unresolved` 時を除く) |
| `resolve_with(source, *, ...)` | `Config` | source 未解決、または解決不能な置換 |
| `is_resolved()` | `bool` | — |
| `to_object()` | `dict / list / scalar` | どこかが未解決 |
| `render_hocon()` | `str` (HOCON テキスト) | 未解決 |

`get_boolean` は `yes`/`no`・`on`/`off` も受け付けます。`get_number` は整数字句なら
`int`、それ以外は `float` を返します。範囲外の数値は `ConfigError` になり、getter が
無限大を返すことはありません。小数や指数表記は float の範囲を超えると範囲外です
(例: クォートした文字列 `"1e999"`)。文字列に書いた整数は、Python の整数の桁数制限
(既定 4300 桁) まで正確に読みます。ただし `get_float` は、float の範囲を超える整数も
拒否します。クォートしない数値が float の範囲を超える場合は、整数でも、`parse` の
時点で `ParseError` になります。

`Config` はトップレベルキーに対する `collections.abc.Mapping` を実装します:
イテレーション、`len(cfg)`、`dict(cfg)`、`**cfg`、`items()` / `values()` が使えます。
`cfg[path]` と `path in cfg` はドット記法のパス式も受け付けます
(`cfg["server.host"]`)。ドットを含むリテラルなトップレベルキーはパス走査より
優先されるため、イテレーションが返すキーは必ずそのまま index できます。
Mapping の意味論は `dict` に従います: 等価性は値ベース (`Config` は同内容の
`dict` と等しい)、空 config は falsy、`Config` は unhashable。明示的な HOCON
`null` は「存在する値」です — `cfg.get(path, default)` は `None` を返し、
`path in cfg` は `True` になります。

完全には解決されていない config では、キーはすべてそろっていて、値だけが未確定です。
イテレーション・`len`・`keys()` は未解決のキーも含み、`path in cfg` もそれらに `True` を
返します。一方、未解決の値を読む操作 (`cfg[path]`、`get`、`items()`、`dict(cfg)`、`==`、
`to_object()`) は `NotResolvedError` を送出します。`has(path)` は送出せず、値が未解決のパスでも
`True` を返します (実装横断の規則。Lightbend の `hasPath` は例外を投げる)。未解決の値の下に
あるパスへの `in` は、まだ答えられないので送出します。

### 型付き decode

`cfg.decode(cls, path=None)` は config 全体 (または `path` の値) から `cls` の
インスタンスを構築します。go.hocon の `Unmarshal` / `UnmarshalPath` と同じ契約です:

- **dataclass** は型ヒントから再帰的に構築します。`field(metadata={"hocon":
  key})` alias がある場合はそのキー**のみ**を照合します (go の struct tag /
  serde の `rename` と同じで、フィールド名への fallback はしない)。alias が
  ない場合は 完全一致 → kebab-case (`pool_size` → `pool-size`) → camelCase
  (`poolSize`) の順で照合し、最初の一致を使います。`metadata={"hocon": "-"}`
  はフィールドを skip します (default が必須)。
  キーが不在のフィールドは dataclass の default を使い、default がなければ
  エラー。config 側の余分なキーは無視します。
- **Pydantic v2 モデル** (`model_validate` を持つ任意のクラス — pydantic を
  import はしない) には decode 済みの素のオブジェクトを丸ごと渡し、検証は
  モデル側に任せます。
- **対応ヒント**: ネストした dataclass、`list[T]` (S15 数値キーオブジェクト
  含む)、`dict[str, T]`、`Optional[T]` / `T | None`、`Any`、
  `str` / `bool` / `int` / `float`、`Enum` (下記)、
  `datetime.timedelta` (HOCON duration、例 `"10s"`)、`Period`、`Config`
  (サブツリーを動的なまま保持)。`cls` 自体も任意の対応式でよく、
  `cfg.decode(list[Server], path="servers")` のように使えます。
- **coercion** は型付き getter に従います: `bool` は `yes`/`on` を受理、
  `str` は非 null スカラーの raw テキストを受理、`int` は整数値の float を
  受理し、整数性は 10 進テキストから判定します (`3.0` → `3`、`2.5` → エラー)。
  HOCON `null` は optional なフィールドにしか decode されません。
- **`Enum`** のメンバーは、書かれたとおりの値 → 名前 → getter と同じ規則による
  スカラーの別の読み方での値、の順で探します: 文字列の `"8080"` (クォート、または
  環境変数) は `IntEnum` のメンバー `8080` に、`yes` は値 `True` のメンバーに、
  非クォートの `5` は値 `"5"` のメンバーに一致します。書かれたとおりの値や名前で
  一致するものはその一致のままです。変換した読み方は、その種類の値を持つメンバーが
  あるときだけ試し、真偽値と数値をまたいだ一致はしません (`"yes"` は `1` に
  一致しない)。値がすべて文字列の Enum と、その `_missing_` には文字列だけが渡ります。

#### 単位つきの値: `hocon.Bytes` / `hocon.Duration` / `hocon.PeriodUnit`

フィールドに単位 marker を付けると、HOCON の byte サイズ / duration / period を
`get_bytes` / `get_duration` / `get_period` と同じ規則で読みます (単位は大文字
小文字を区別、単位なしの数値は bytes / ms / 日、byte サイズは非負、period は
整数)。marker が受け持つのは単位の
構文だけで、制約は型の側に置きます:

```python
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

import hocon
from pydantic import BaseModel, Field

@dataclass
class Server:
    max_body: Annotated[int, hocon.Bytes()]          # "64KiB" → 65536
    cache: Annotated[float, hocon.Bytes("MiB")]      # "512KiB" → 0.5
    timeout: Annotated[timedelta, hocon.Duration()]  # "30m" → 0:30:00
    retry_s: Annotated[float, hocon.Duration("s")]   # "1.5m" → 90.0
    billing: Annotated[hocon.Period, hocon.PeriodUnit()]  # "1m" → 1 か月
    ttl_s: Annotated[int, hocon.Duration("s", require_unit=True)]  # "30s" → 30、30 はエラー

class Limits(BaseModel):  # Pydantic v2 モデルでも同じ marker が使える
    max_body: Annotated[int, hocon.Bytes(), Field(gt=1024)]
```

- `Bytes(unit="B")` は `int` / `float` に、`Duration(unit="ms")` は `int` /
  `float` / `timedelta` に付けます。`unit` は出力単位の token です (`kB` ではなく
  `KB`。[Duration / Period / Byte サイズ](#duration--period--byte-サイズ) を参照)。`int` フィールドは結果が整数でなければ
  エラーです (`"512B"` を `KiB` で読む場合など)。`PeriodUnit()` は
  `hocon.Period` に付けます。dataclass では marker のない `Period` フィールドも
  同じように読み、Pydantic モデルで period を読むにはこの marker を使います。
  `Optional`、`list[...]`、`dict[str, ...]` の中でも使えます。
- `require_unit=True` (キーワード専用、既定は `False`、どの marker にもある) は、
  単位を書いていない値を拒否します: 数値 (`ttl = 30`、`1e3`) と、数値だけの
  文字列 (`"30"`。環境変数はこの形で渡ります)。これがないと、そうした値は既定の
  単位で読まれるので、`ttl-seconds = 30` から `ttl = 30` に移したキーは黙って
  30 ms になります。`30s`、`"30 s"`、`"1e3ms"`、`64KiB`、`2w` はこれまでどおり
  読みます。値は先に読まれるので、読めない値はそれ自身のエラーのままです。単位が
  ないときのメッセージには値を入れません (`duration must name its unit at ttl`)。
  getter にはこのオプションはありません。
- エラーにはキーのパスが入ります (`invalid byte size at server.max-body:
  '64KB'`)。Pydantic モデルでは、そのフィールドの位置の validation error に
  なります。
- marker が働くのは、`Config.decode` が config から読んだ値に対してだけです
  (Pydantic では、decode の `model_validate` 呼び出しに付ける validation
  context で判定します)。モデルの直接構築、`default_factory`、
  `model_validate(model.model_dump())`、JSON の round-trip では、フィールドは
  素の型として検証されるので、値が二重に変換されることはありません
  (`Limits(max_body=65536)` は `65536` のまま)。`validate_default=True` の
  default は decode の検証の一部として読まれるので、HOCON の形 (`"1.5m"`) で
  書きます。`__init__` を override したモデルには validation context が
  渡らない (Pydantic の制約) ため、その中の marker は働きません。`__init__` の
  override ではなく `model_validator` を使ってください。
- kebab-case / camelCase でのキーの照合は dataclass の機能です。Pydantic モデルには
  キーが書いたとおりに渡るので、HOCON のキー `max-body` には field の alias
  (`Field(alias="max-body")`、またはモデルの `alias_generator`) が要ります。
  あるいは config のキーを field 名に合わせます (`max_body`)。どちらもないと
  Pydantic はその field を missing と報告します。
- Pydantic モデルには素の値が渡るため、数値はソースのテキストではなく値として
  読まれます。結果は同じです (`1e3` はどの経路でも `1000`)。違うのは、float が
  保てる桁数より有効桁の多い非クォートの数値 (Pydantic には丸められた値が渡る) と、
  非クォートの `-0` (Pydantic には `0` が渡る) だけです。
- 数値キーのオブジェクト (`xs { "0" = 5, "1" = 6 }`) は Pydantic モデルには
  オブジェクトのまま渡るので、そこの `list[int]` フィールドは受け付けません。
  dataclass の経路と `get_list` はリストとして読みます (S15)。配列で書くか、
  dataclass に decode してください ([#56](https://github.com/o3co/py.hocon/issues/56))。
- Pydantic モデルで marker のない `timedelta` フィールドは、Pydantic 自身の
  規則 (ISO 8601、単位なしの数値は秒) で読まれます。HOCON の duration として
  読むには `Annotated[timedelta, hocon.Duration()]` を使います。

### 値ファクトリ

```python
from hocon import from_map, empty

cfg = from_map({"server": {"host": "localhost", "port": 8080}})
cfg.get_int("server.port")   # 8080

empty()                      # キーなしの解決済み Config
```

`from_map` のキーはパス式ではなく **プレーンキー** として扱われます —
`{"a.b": 1}` は `a.b` という名前のトップレベルキーになります。

### 構造アクセス

デコード済みの `to_object()` / `get()` に加え、`get_value()` は生の値ツリーを公開し、
スタンドアロンのアクセサで内省できます:

```python
from hocon import as_string, as_object, is_scalar, is_null

node = cfg.get_value("server")      # HoconValue
as_object(node)                     # dict[str, HoconValue] | None
is_scalar(cfg.get_value("server.port"))   # True
```

### HOCON への書き出し

`render_hocon()` は解決済みの config を HOCON テキストとして書き出します。保証するのは
バイト単位の形式ではなく round-trip です。出力をパースし直すと値ツリーがそのまま
再現されるので、クォートを外すと別の型として読まれるスカラーはクォートします
(`{"port": "8080"}` は `port = "8080"` となり、文字列のまま)。ルートのフィールドは
波括弧なし、ネストしたオブジェクトは `key { … }` になり、未解決の config では
`NotResolvedError` を送出します:

```python
from hocon import from_map

cfg = from_map({"server": {"host": "localhost", "port": 8080}})
print(cfg.render_hocon())
# server {
#   host = localhost
#   port = 8080
# }
```

置換とコメントは表現されません。解決済みの値ツリーはそれらを持たないためです。
go.hocon `RenderHOCON`、ts.hocon `renderHocon()`、rs.hocon `render_hocon()` と同じ契約です。

### 遅延解決

ランタイム設定注入のため、パース・fallback 重ね・解決を分離できます:

```python
import hocon
from hocon import from_map

# 1. 解決せずにパース — 置換は遅延
cfg = hocon.parse(
    'version = ${shortversion}-${CI_RUN_NUMBER}\n'
    'variables { shortversion = "1.2.3" }',
    resolve_substitutions=False,
)
cfg.is_resolved()   # False — ${CI_RUN_NUMBER} が未解決

# 2. ランタイム fallback を重ねる
runtime = from_map({"CI_RUN_NUMBER": "42"})
variables = cfg.get_config("variables")
merged = cfg.with_fallback(runtime).with_fallback(variables)

# 3. fallback スタック全体を解決
resolved = merged.resolve(use_system_environment=False)
resolved.get_string("version")   # "1.2.3-42"
```

`resolve_with` は source のキーを結果にマージせず、source を lookup として receiver を
解決します:

```python
receiver = hocon.parse("r = ${key}", resolve_substitutions=False)
source = from_map({"key": "val"})
result = receiver.resolve_with(source)
result.has("key")        # False — source のキーは含まれない
result.get_string("r")   # "val"
```

## エラー型

```python
from hocon import (
    ParseError,          # 字句/構文エラー: .line, .col, .file
    ResolveError,        # 置換/include エラー: .path, .line, .col, .file
    PackageLookupError,  # include package(...) 未発見 (ResolveError のサブクラス)
    ResolutionLimitError,  # 循環の打ち切り後の暴走 (ResolveError のサブクラス)
    ConfigError,         # 型不一致・パス不在: .path
    NotResolvedError,    # 未解決パスへの getter (ConfigError のサブクラス)
)
```

`.file` は `ParseError` と `ResolveError` の両方にありますが、多くのエラーでは `None` です。
`parse_file` は値を入れず、include 先のファイル内のエラーはそのファイルでの行と列を返しますが、
ファイル名は返しません。include が見つからない場合と循環した場合は、ファイル名を `.path` と
メッセージに入れ、行と列は 0 です。

| 型 | 発生する場面 |
|------|------|
| `ParseError` | 字句解析・構文解析中の構文エラー (行と列を含む) |
| `ResolveError` | 置換の失敗、循環参照、required include の不在 |
| `PackageLookupError` | `include package(...)` が見つからない |
| `ResolutionLimitError` | optional な循環が打ち切られた後、解決が 100,000 回の lookup か文書の値 1 つあたり 10,000 の重みを超えた (xx.hocon resolution-model §10.3) |
| `ConfigError` | 値アクセス時のキー不在や型不一致。配列がルートの文書 (S3.5) では `parse` / `parse_file` も送出する |
| `NotResolvedError` | 未解決の置換を持つパスに getter を呼んだ。`allow_unresolved` で未解決のまま残ったマージを通るパスを置換が参照したときは `resolve()` も送出する |

## HOCON の例

```hocon
# コメントは # または //
database {
  host = "db.example.com"
  port = 5432
  url  = "jdbc:"${database.host}":"${database.port}
}

# 重複キーは deep-merge (スカラーは後勝ち)
server { host = localhost }
server { port = 8080 }      // 結果: { host: "localhost", port: 8080 }

# 自己参照追記
path = "/usr/bin"
path = ${path}":/usr/local/bin"

# += 省略記法
items = [1]
items += 2
items += 3   // [1, 2, 3]

# include
include "defaults.conf"
include file("overrides.conf")

# トリプルクォート複数行文字列
description = """
  This is a
  multiline string.
"""

# 非クォート文字列
path = /usr/local/bin
```

### Duration / Period / Byte サイズ

```python
from hocon import Period

c = hocon.parse("""
    timeout   = "30s"
    cache-ttl = "5m"
    retention = "2w"
    max-size  = "512MiB"
""")

c.get_duration("timeout")         # 30000.0 (ms)
c.get_duration("timeout", "s")    # 30.0
c.get_duration("cache-ttl", "m")  # 5.0
c.get_period("retention")         # Period(years=0, months=0, days=14)
c.get_bytes("max-size")           # 536870912 (bytes)
c.get_bytes("max-size", "MiB")    # 512.0
```

Duration 単位: `ns` / `us` / `ms` / `s` / `m` / `h` / `d` (および `seconds` 等の
長形式)。単位名は **大文字小文字を区別** し小文字のみ (HOCON 仕様 S19.8)。Byte 単位は
Lightbend の表どおり大文字小文字を区別します: `B`/`b`、`kB` (10 の冪。`KB` と `kb`
はエラー)、`KiB`/`Ki` (2 の冪)、`MB`/`MiB`、`GB`/`GiB`、`TB`/`TiB` から `YB`/`YiB`
まで、小文字の長形式 (`kilobytes`、`mebibytes` など)、1 文字の 2 の冪は大文字・
小文字の両方 (`K`/`k`、S21.4)。数値には指数を付けられます (`1e3ms`、`2E2KiB`、
`1e-3kB` は 1 byte)。計算は正確な 10 進数で行います (E20): `1.001s` は
ちょうど `1001` ms、小数の byte サイズは正確な積を 0 方向に切り捨てます
(`1.0009kB` は `1000` bytes)。float の範囲を超える duration はエラーで、`inf` には
なりません (E21)。byte サイズは 2^53 bytes (約 9 PB) 未満でなければなりません。
`8PB` は読めますが、`10PB` や `1YB` は `ConfigError` になるので、最大級の単位は
小数でしか収まりません (`0.000000001YiB`)。

**出力単位は、別の短い token の集合です。** `get_duration` / `get_bytes` と
`hocon.Duration` / `hocon.Bytes` marker の `unit` 引数は *結果* の単位を指定し、
次の token だけを受け付けます:

| 結果 | `unit` の token | 既定 |
|---|---|---|
| `get_duration`、`hocon.Duration` | `ns`、`us`、`ms`、`s`、`m`、`h`、`d` | `ms` |
| `get_bytes`、`hocon.Bytes` | `B`、`KB`、`KiB`、`MB`、`MiB`、`GB`、`GiB`、`TB`、`TiB` | `B` |

これは config に書く綴りとは違います。ここでの `KB` は 1000 bytes の意味で、config
では `kB` と書きます (config で `KB` と書くとエラー)。`seconds` のような長形式も
受け付けません。marker は未知の token を構築時に拒否します (`hocon.Bytes("kB")` は
`ValueError`)。getter は不正な値として報告する (`get_bytes("v", "kB")` は
`invalid byte size at v`) ので、正しそうな値が拒否されたら、まず token を確認して
ください。

`get_period` (仕様 S20.1–S20.4) は `Period(years, months, days)` (frozen
dataclass、rs.hocon の `Period` struct 準拠) を返します。単位: `d`/`day`/`days`
(単位なしの数値の default)、`w`/`week`/`weeks` (days に換算)、
`m`/`mo`/`month`/`months`、`y`/`year`/`years` — duration と同じく小文字のみ。
Period は **整数のみ** (Lightbend `Integer.parseInt`) で、`"7.5"` のような小数は
`ConfigError` になります (`get_duration` / `get_bytes` は小数可)。負の period は
許容されます。

## パフォーマンス

`benchmarks/bench.py` による目安値 (各反復でパース + `get_string` lookup)。
`make bench` で自環境で再現できます。

| シナリオ | ops/sec | 1 回あたり |
|---|---|---|
| 小 (10 keys) | ~5,700 | ~175 µs |
| 中 (100 keys) | ~600 | ~1.7 ms |
| 大 (1,000 keys) | ~57 | ~17.7 ms |
| 置換 10 | ~3,700 | ~270 µs |
| 置換 50 | ~800 | ~1.2 ms |
| 置換 100 | ~400 | ~2.5 ms |
| ネスト深さ 5 | ~8,500 | ~117 µs |
| ネスト深さ 10 | ~4,600 | ~220 µs |
| ネスト深さ 20 | ~2,000 | ~500 µs |

pure-Python のため、コンパイル / V8 系の sibling (go / rs / ts) より概ね 30〜40 倍
遅くなります。起動時に一度読むだけの通常の設定なら無視できるコストで、1,000 key でも
20 ms 未満でパースできます。ホットパスで巨大な設定を扱う場合は `Config` をキャッシュ
してください。

## 比較

✅ 完全サポート / ⚠️ 部分的 / ❌ 非対応

### HOCON 実装

[pyhocon](https://github.com/chimpler/pyhocon) **v0.3.63** と 2026-12-19 に比較。py.hocon の列は **v1.14.4** の内容です。

| 機能 | py.hocon | pyhocon v0.3.63 |
| --- | :---: | :---: |
| 代入（`${path}`、自己参照を含む） | ✅ | ✅ |
| オプショナル代入（`${?path}`） | ✅ | ✅ |
| 環境変数フォールバック | ✅ | ✅ |
| Include（`include "file"` / `file(...)`） | ✅ | ✅ |
| 拡張子なしの include（`include "app"` → `.conf` / `.json` / `.properties`） | ✅ | ❌（パスをそのまま開く） |
| `include required(...)` | ✅ | ✅ |
| `include url(...)` | ❌（設計上の判断 — [既知の制限](#既知の制限) を参照） | ✅ |
| `include package(...)` | ⚠️（`package("id", "file")` はファイルシステム規約で探す。インストール済みの Python パッケージには独自の `package_resolver` が必要 — [既知の制限](#既知の制限) を参照） | ✅（`package("pkg:path")`: インストール済みの Python パッケージを `importlib` で探す） |
| glob include（`include "conf.d/*.conf"`、HOCON.md 外） | ❌（パターンをそのままのパスとして読むので、required でない include は何も読み込まず、`required(...)` ではファイルが見つからないエラーになる） | ✅ |
| `.properties` の include | ✅ | ⚠️（HOCON として読むため、HOCON としても正しいファイルしか読めない） |
| include の循環検出 | ✅ | ❌（循環すると `RecursionError` になる） |
| オブジェクト / 配列の連結 | ✅ | ✅ |
| `+=` 追記 | ✅ | ⚠️（`a += [x]` は要素 1 つの追加ではなく配列の連結になる。スカラーを渡すと値が置き換わるか例外になる） |
| Duration パース（`30s`、`5m`） | ✅（`get_duration`） | ⚠️（クォートなしの整数値のみ。パース時に `timedelta`、`python-dateutil` があれば `relativedelta` へ変換） |
| Period パース（`2w`、`3mo`、`1y`） | ✅（`get_period`） | ⚠️（月と年には `Duration` extra の `python-dateutil` が必要。パース時に変換） |
| バイトサイズパース（`512MB`） | ✅（`get_bytes`） | ❌（文字列のまま） |
| 遅延解決（parse / `with_fallback` / resolve） | ✅ | ✅ |
| `dict` から設定を作る | ✅（`from_map`） | ✅（`ConfigFactory.from_dict`） |
| dict 形式のアクセス（`cfg["a.b"]`） | ✅（読み取り専用の `Mapping`） | ✅（`OrderedDict` のサブクラス） |
| その場での変更（`put` / `pop`） | ❌（`Config` には変更用の API がない。`from_map` + `with_fallback` で重ねる） | ✅ |
| 型付き decode（dataclass / Pydantic v2） | ✅（`cfg.decode(cls)`） | ❌ |
| 行 / 列を持つエラー | ✅（`ParseError` / `ResolveError` が `.line` / `.col` を持つ。include 先のファイル内のエラーはそのファイルでの行 / 列を返すが、ファイル名は返さない。include が見つからない場合と循環した場合はファイル名を返し、行は持たない） | ⚠️（構文エラーは `lineno` / `col` を持つ pyparsing の例外。代入エラーの行 / 列はメッセージ内のみ） |
| HOCON への書き出し | ✅（`render_hocon()`） | ✅（`HOCONConverter.to_hocon`） |
| JSON / YAML / .properties への変換 | ⚠️（JSON は `json.dumps(cfg.to_object())`。YAML と .properties は別ツールの [hocon2](https://github.com/o3co/hocon2) CLI） | ✅（`HOCONConverter`） |
| コマンドラインツール | ❌（別ツールの [hocon2](https://github.com/o3co/hocon2) CLI を使う） | ✅（`pyhocon`: HOCON → JSON / YAML / .properties / HOCON） |
| フォーマットアダプタ（env、`.env`、TOML、YAML、JSON5、JSONC、.properties） | ✅（[フォーマットアダプタ](#フォーマットアダプタ) を参照） | ❌ |
| 型ヒント（`py.typed`） | ✅ | ❌ |
| 対応 Python バージョン | 3.11+ | 3.7–3.12（classifiers。`python_requires` の指定なし） |
| 実行時の依存 | なし（標準ライブラリのみ）。optional の YAML アダプタ（`yaml` extra）では `ruamel.yaml>=0.18` | `pyparsing>=3.0.0`。`Duration` extra では `python-dateutil` も |

fixture 単位の準拠は別に計測しています。2026-12-19 のライブラリ横断スナップショット
([xx.hocon `docs/ecosystem-conformance.md`](https://github.com/o3co/xx.hocon/blob/main/docs/ecosystem-conformance.md)、
py.hocon v1.14.4 が固定している fixture corpus で計測) では、上の表と同じ pyhocon 0.3.63 が
spec corpus 173 件中 129 件 (74.6%)、Lightbend suite 8/16 を通過し、py.hocon v1.14.4 は
173/173 と 14/16 でした。

## 仕様準拠

[Lightbend HOCON 仕様](https://github.com/lightbend/config/blob/main/HOCON.md)への
準拠は [`docs/spec-compliance.md`](docs/spec-compliance.md) に項目単位で記録。
横断値は [`xx.hocon/docs/compliance-matrix.md`](https://github.com/o3co/xx.hocon/blob/main/docs/compliance-matrix.md)
を参照。

| コーパス (py.hocon 自身のハーネス、2026-10-16 時点の xx.hocon main) | py.hocon |
|---|---:|
| Spec corpus | **154/154 (100.0%)** |
| 期待出力のある Lightbend fixture | **12/14** |

held-out の Lightbend 2 件 (`test01`、`test03`) は JVM system property
(`${?java.version}` / `${?user.home}`) を参照し、JVM の中でしか解決できないので、
非 JVM パーサーはこの 2 件を通せません。現在のコーパスで測り直すには
`make testdata && make test` を実行します。ライブラリ横断のスナップショット
([xx.hocon `docs/ecosystem-conformance.md`](https://github.com/o3co/xx.hocon/blob/main/docs/ecosystem-conformance.md)、
2026-12-19 に v1.14.4 で計測。そのリリースが固定しているコーパスを、スナップショット側の
数え方で spec corpus 173 件・Lightbend suite 16 件と数え、py.hocon は 173/173 と 14/16) でも、py.hocon は go.hocon / rs.hocon / ts.hocon と同値です。

## 関連プロジェクト

| プロジェクト | 言語 | レジストリ | 説明 |
|---------|----------|----------|-------------|
| [ts.hocon](https://github.com/o3co/ts.hocon) | TypeScript | [npm](https://www.npmjs.com/package/@o3co/ts.hocon) | TypeScript/Node.js 向け HOCON パーサー |
| [go.hocon](https://github.com/o3co/go.hocon) | Go | [pkg.go.dev](https://pkg.go.dev/github.com/o3co/go.hocon) | Go 向け HOCON パーサー |
| [rs.hocon](https://github.com/o3co/rs.hocon) | Rust | [crates.io](https://crates.io/crates/hocon-parser) | Rust 向け HOCON パーサー |
| [hocon2](https://github.com/o3co/hocon2) | Go | [pkg.go.dev](https://pkg.go.dev/github.com/o3co/hocon2) | HOCON → JSON/YAML/TOML/Properties CLI |

4 つのパーサー実装は、どれも同じ Lightbend HOCON 仕様に照らして準拠状況を追跡しています。実装ごとの
準拠率は [実装横断のまとめ](https://github.com/o3co/xx.hocon/blob/main/docs/compliance-matrix.md)
を参照してください。

## ベストプラクティス

### 設定の構造

- **ドメインで分割する**: 論理単位ごとにファイルを分ける (`database.conf`,
  `server.conf`, `logging.conf`)
- **合成には `include` を使う**: ドメイン別ファイルを組み合わせて全体を構成する
- **設定にロジックを持ち込まない**: HOCON は宣言的なデータのためのもので、条件分岐や
  計算のためのものではありません

### 環境変数

- **`${ENV}` は最小限に**: `${?ENV}` (optional) と設定側の妥当な default を優先する
- **ローカル開発で環境変数を必須にしない**: 何も設定しなくても default で動くようにする
- **必要な環境変数を文書化する**: プロジェクトの README か `.env.example` に列挙する
- **名前空間ごとマウントする場合**: `hocon.adapters.env` が prefix 配下をまとめて
  サブツリーにします (`APP_DB__HOST` → `db.host`)。階層の区切りは `__` **のみ**です —
  [フォーマットアダプタ](#フォーマットアダプタ)を参照

### dev / prod の分離

```text
config/
├── application.conf    # 共通の default
├── dev.conf            # include "application.conf" + dev 用の上書き
└── prod.conf           # include "application.conf" + prod 用の上書き
```

### バリデーション

設定の検証は利用箇所ではなく起動時に行います。型付きの構造 (dataclass / `attrs` /
Pydantic) に読み込むと、エラーが早期に表面化します:

```python
from dataclasses import dataclass
import hocon

@dataclass
class ServerConfig:
    host: str
    port: int

cfg = hocon.parse_file("application.conf")
server = cfg.decode(ServerConfig, path="server")
# フィールド欠落や型不一致は起動時に fail する
```

## フォーマットアダプタ

**他のプログラム**が所有する設定ファイルを HOCON としてマウントでき、自分の
ドキュメントの `${...}` からその中身を参照できます:

```python
import hocon
from hocon.adapters import env

base = env.load(prefix="APP_")               # APP_DB__HOST -> db.host
cfg = hocon.parse(src, resolve_substitutions=False)
merged = cfg.with_fallback(base).resolve()
```

解決を遅らせるのが重要です: 素の `parse` はパースしながら解決するため、fallback を
付ける前に `${...}` の解決が失敗してしまいます。

| モジュール | 追加インストール | 備考 |
| --- | --- | --- |
| `hocon.adapters.properties` | — | `java.util.Properties`。`include` と構文層を共有 |
| `hocon.adapters.env` | — | prefix 付き名前空間をまとめてマウント。`.env` も読める |
| `hocon.adapters.jsonc` | — | コメントと trailing comma 付き JSON |
| `hocon.adapters.json5` | — | JSON5 1.0.0、手書き scanner |
| `hocon.adapters.toml` | — | Python 3.11 同梱の `tomllib` 経由 |
| `hocon.adapters.yaml` | `pip install hocon-parser[yaml]` | `ruamel.yaml` 経由 |

依存が要るのは YAML だけで、base install は pure stdlib のままです。プレーンな JSON に
アダプタは不要です — HOCON は JSON の上位集合なので `hocon.parse` がそのまま受け付け
ます。

外部のデータはデータのままです: マウントした値の中の `${a.b}` は参照ではなくただの
文字列になります。そのファイルは HOCON の構文に同意していないプログラムのものだから
です。

### 間違えやすいマッピング規則

**env — 階層の区切りは `__` のみ。** 変数名の中の `.` は階層ではなくキーの文字なので、
2 つの綴りは別のパスになります:

```python
cfg = env.load("APP_", {"APP_FOO__BAR": "nested", "APP_FOO.BAR": "literal"})
cfg.get_string("foo.bar")      # "nested"  — APP_FOO__BAR 由来
cfg.get_string('"foo.bar"')    # "literal" — APP_FOO.BAR 由来、クォートした 1 キー
```

別のパスである以上、衝突もしません。本当の衝突 (小文字化して同じパスになる
`APP_A__B` と `APP_a__b`) はエラーです — 環境変数の列挙順に優劣を決める根拠がない
ためです。`.env` ファイルは行の順序が確定しているので、そちらは後勝ちになります。
セグメントの小文字化は **ASCII のみ** (`A`–`Z` だけで、それ以外の符号位置はそのまま)
です — 各言語の Unicode 規則を継承すると実装間でマッピングがずれるためです。単一の
`_` はセグメントの一部として残ります (`APP_DB__MAX_CONN` → `db.max_conn`)。

**env — UTF-8 として不正なエントリは値にならない。** Python は環境変数を
`surrogateescape` でデコードするため、デコードできないバイトは lone surrogate として
残り、後段で encode したときに初めて例外になります。扱いは「その変数を要求したか」で
決まります: `${VAR}` / `${?VAR}` は **存在しないもの**として扱い (optional は default に
フォールバック、必須形は通常の未解決エラー)、`env.load(prefix=...)` は mount した prefix
の内側にそのエントリがあれば **エラー**にします — 黙って落とすと、設定が欠けたまま
subtree だけが完全に見えてしまうためです。prefix の外側は検査しないので、無関係な
変数がデコード不能でも mount は壊れません。

**jsonc — コメントはトークンを分割する。** コメントは空白に置き換えて除去されるため、
`{"a": 1/*x*/2}` は `{"a": 12}` ではなく構文エラーになります。`//` コメントは LF
だけでなく CR でも終わります (VS Code が読む方言に合わせています)。

**json5 — 方言の所有者は reference implementation。** 文法は `json5` npm パッケージが
読む JSON5 1.0.0 です。そのため U+2028/U+2029 は `//` コメントを**終端します**
(jsonc とは意図的に異なります — あちらの所有者はコメントを素通しします)。マッピング
仕様の方が厳しい箇所は仕様が勝ちます: `Infinity`/`NaN` はどの綴りでもエラー、16 進・
10 進の整数は int64 に収まる必要があり、対にならない `\uXXXX` サロゲートはエラー、
重複キーは HOCON 流 (オブジェクト同士は merge、それ以外は後勝ち) です。

**properties — すべてのキーが普通のキー。** `__proto__` / `constructor` /
`prototype` も他のキーと同じく値ごと保持されます。Python の `dict` に汚染される
prototype は存在しないので、除外は行いません。

**全フォーマット共通 — 整数は int64、BOM はキーの一部ではない。** 取り込んだ整数が
`[-2^63, 2^63-1]` の範囲外ならエラーです (他実装が保持できない値を受け入れないため)。
先頭の UTF-8 BOM は各 `parse_file` が除去するので、最初のキーに紛れ込みません。

YAML のスカラー解決はライブラリの責務で、本パッケージの保証ではありません。
`ruamel.yaml` は YAML 1.2 を読むので `no` は文字列 `"no"` のままです。PyYAML は
YAML 1.1 で `False` に解決してしまう (Norway problem) ため default にしていません。
別のライブラリを使いたい場合は、呼び出し側でデコードしたツリーを渡します:

```python
import yaml as pyyaml
from hocon.adapters.yaml import from_value

cfg = from_value(pyyaml.safe_load(src), "their-file.yml")
```

## 既知の制限

- **`include url(...)`** 非対応。リモート設定の取得はパーサーの範囲外です。HTTP
  クライアントで取得して `parse()` に渡してください。
- **`include classpath(...)`** 非対応。JVM 固有の include 形式です。
- **`include package(...)`** は Python パッケージマネージャ探索ではなく filesystem
  規約 (`<base>/<id>/<file>`。`<base>` は `resolve_from`、`base_dir`、include 元
  ファイルのディレクトリ、カレントディレクトリのうち最初に当てはまるもの) で解決
  します。他方式は `package_resolver` を渡してください。
- **watch/reload なし** — ロード時にパースします。ライブリロードは変更時に
  `parse()` / `parse_file()` を再実行してください。
- **ストリーミングパーサーなし** — 入力全体をメモリに読み込みます。信頼できない入力は
  パース前にサイズを検証してください。

## セキュリティ上の考慮

信頼できない HOCON 入力をパースする際:

- **include のパストラバーサル:** `include "../../../etc/passwd"` は `base_dir`
  基準で解決されます。信頼できない入力ではパスを検証する `read_file` を渡してください。
- **入力サイズ:** 組み込みの上限はありません。信頼できない入力は `parse()` 前に
  サイズを検証してください。
- **include 深さ:** 深い include 連鎖によるスタックオーバーフローを防ぐため 50 段に
  制限しています。
- **対応づけたパスの深さ:** 環境変数の `__` 区切りのセグメントと、Properties ファイルの
  ドット区切りのキーは 64 セグメントまでです。1 つの名前が任意の深さの連鎖を 1 本作るので、
  上限がないと、1.5 kB の変数名でインタプリタのスタックを使い果たすのに十分でした。rs.hocon も同じ
  対応づけを 64 で制限しています。
- **文書のネストの深さ:** 上限はありません。インタプリタのスタックを超えてネストした文書や、
  スタックを超える長さの置換の連鎖を末端から読む場合は、`ParseError` (`parse` / `parse_file` から)、
  `ResolveError` (`Config.resolve` / `resolve_with` から。receiver と source の変換を含む)、
  `ConfigError` (`from_map` と、値をたどる他の `Config` のメソッド: `with_fallback`、ゲッター、
  `to_object`、`decode`、`render_hocon`、`[]`、`in`、`==` から) または `AdapterError` (各フォーマット
  アダプタから。64 セグメントを超える対応づけパスは上記のとおり別に拒否されます) として失敗し、素の
  `RecursionError` にはなりません (そのような値の `copy.deepcopy` と `pickle` は Python 自身の処理で、
  対象外です)。`decode` が呼ぶコード
  (dataclass の `__post_init__` やバリデータ) が送出した `RecursionError` も同じように報告されます。

  Python の既定の再帰上限 (1000) で、浅いコードから呼び出した場合、**オブジェクトのネスト約 300 段**、
  **配列のネスト約 450 段**までの文書は読み込め、それより少し深いと失敗します。Lightbend (オブジェクト約 3,300 段)、
  go.hocon (5,000 段)、ts.hocon (3,000 段) よりずっと浅いので、それらが読み込める設定がここでは失敗することが
  あります。平らな文書でも、置換を通じて上限に達することがあります。置換が作る値の深さによる場合と、参照の
  連鎖を末端から読む場合です。確かめた形の中で最も早く達するのは、オプショナルな置換の連鎖を循環させたもの
  (`c0 = ${?cN}`、`c1 = { v = ${?c0} }`、…) で、200 から 300 リンクの間で失敗します。
  また、`parse` が返した値でも、`to_object` のように値をたどるメソッドには深すぎることがあります。
  正確な深さは、呼び出し側のコードが深いほど小さくなり、`sys.setrecursionlimit` を上げると大きくなります。
  固定の段数に頼らず、信頼できない入力はパースの前にサイズを検証してください (上記)。

## 開発

```sh
make setup      # .venv 作成 + dev 依存インストール (python3.11+ が必要)
make check      # ruff + mypy --strict + pytest
make bench      # マイクロベンチ実行
make testdata   # o3co/xx.hocon から conformance コーパスを同期
```

詳細は [CONTRIBUTING.md](CONTRIBUTING.md) を参照。

## ライセンス

Apache License 2.0 — [LICENSE](LICENSE) 参照。

Copyright 2026 1o1 Co. Ltd.

## Attribution

[Claude Code](https://claude.ai/claude-code) で end-to-end に設計・実装し、
[ts.hocon](https://github.com/o3co/ts.hocon) から移植しました。
