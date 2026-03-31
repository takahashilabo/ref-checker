# ref-checker

参考文献リストを1行ずつ読み取り、各行に含まれるDOIが doi.org で解決できるかを確認するCLIツールです。

## セットアップ

```bash
uv sync
```

## 使い方

プロジェクト直下の `ref` をチェックする場合:

```bash
uv run ref-checker
```

別ファイルを指定する場合:

```bash
uv run ref-checker path/to/references.txt
```

JSONで出力する場合:

```bash
uv run ref-checker ref --json
```

元の行も見たい場合:

```bash
uv run ref-checker ref --verbose
```

## 判定

- `OK`: DOIが doi.org で解決できた
- `INVALID`: DOIが見つからなかった
- `NO_DOI`: 行内からDOIを抽出できなかった
- `ERROR`: ネットワークエラーまたは想定外の応答

終了コードは、全件成功で `0`、`INVALID` または `NO_DOI` を含む場合は `1`、`ERROR` を含む場合は `2` です。