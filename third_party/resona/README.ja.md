<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg" />
    <img src="assets/banner-light.svg" alt="知音 · Resona" width="100%" />
  </picture>
</p>

<br/>

<h2 align="center">聴いて。見つけて。すぐ聴ける。</h2>

<p align="center">
  動画や音声クリップ、再生中のタブから耳に残るメロディをキャッチ——本物の原曲を見つけて、ちょうどその瞬間から再生します。<br/>
  実況や倍速編集がかかっていても、手元のマイ OST フォルダからでも見つけ出せます。
</p>

<p align="center">
  <sub>
    <a href="LICENSE">MIT License</a> &nbsp;·&nbsp;
    無料・オープンソース &nbsp;·&nbsp;
    14 言語 &nbsp;·&nbsp;
    <a href="https://github.com/HerrFaustus/resona/actions/workflows/ci.yml">CI Passing</a>
  </sub>
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;·&nbsp;
  <a href="README.zh-CN.md">简体中文</a> &nbsp;·&nbsp;
  <b>日本語</b>
  &nbsp;&nbsp;&nbsp;|&nbsp;&nbsp;&nbsp;
  <a href="#3-行ですぐに">クイックスタート</a> &nbsp;·&nbsp;
  <a href="#耳に残るすべてのメロディのために">特徴</a> &nbsp;·&nbsp;
  <a href="#静かなネイティブ体験">アプリ体験</a> &nbsp;·&nbsp;
  <a href="#仕組みと開発者向け仕様">仕組みと仕様</a>
</p>

<br/>

<p align="center">
  <img src="assets/screenshot-spectrum.png" alt="知音 · Resona — 耳に残るメロディを見つけて、その瞬間から再生" width="98%" />
  <br/>
  <sub>
    リンクを貼る、ファイルを落とす、あるいはその場で録音。曲が見つかった瞬間に一致箇所へジャンプ——波形とスペクトルの切替えや、好きなフレーズのドラッグ A–B ループも自在です。
  </sub>
</p>

<br/>

---

<br/>

<h2 align="center" id="3-行ですぐに">3 行ですぐに。</h2>

<p align="center">
  自分のパソコン上でそのまま動作。アカウント登録も面倒な初期設定も不要です。
</p>

```bash
git clone https://github.com/HerrFaustus/resona.git && cd resona
pip install -e ".[all]"
resona config --lang ja && resona ui
```

<p align="center">
  <sub>
    <code>http://127.0.0.1:8765</code> で起動 &nbsp;·&nbsp; Python 3.10+ 対応
  </sub>
</p>

<br/>

---

<br/>

<h2 align="center" id="耳に残るすべてのメロディのために">耳に残る、すべてのメロディのために。</h2>

<p align="center">
  通常の曲検索は実況の声や少しの倍速で諦めたり、まったく別の曲を返したりしがちです。<br/>
  知音はあらゆる手がかりを同時に探し、本当に同じ曲だと確かめてから届けます。
</p>

<br/>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/bento-ja-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/bento-ja-light.svg" />
    <img src="assets/bento-ja-light.svg" alt="知音のハイライト：同時検索・本物だけをその瞬間から・オフライン曲庫・実況や倍速にも対応" width="100%" />
  </picture>
</p>

<br/>

---

<br/>

<h2 align="center" id="静かなネイティブ体験">静かなネイティブ体験。</h2>

<p align="center">
  ライト／ダーク両対応の落ち着いたプレーヤー。14 言語に対応し、<br/>
  あなたと探していた音楽のあいだに余計なノイズを置きません。
</p>

<br/>

<p align="center">
  <img src="assets/screenshot-light.png" alt="Resona ライトテーマと + ローカル曲庫を追加" width="94%" />
  <br/>
  <sub><b>音源の切替えもワンタップ</b> — 各音源を自由に ON/OFF。<code>+ ローカル曲庫を追加</code> から手元の OST フォルダをいくつでも追加できます。</sub>
</p>

<br/>

<p align="center">
  <img src="assets/screenshot-record.png" alt="システム音声・マイク録音タブ" width="48%" />&nbsp;<img src="assets/screenshot-settings.png" alt="任意設定" width="48%" />
  <br/>
  <sub><b>いま流れている音をそのまま録音</b>（システム音声 / マイク） &nbsp;&nbsp;·&nbsp;&nbsp; <b>任意の鼻歌・商用曲庫ブースト</b></sub>
</p>

<br/>

- **見つかった瞬間、好きなフレーズから再生。** 原曲が見つかると下部プレーヤーにフル尺で読み込まれ、緑にハイライトされた一致箇所からそのまま鳴り始めます。
- **ドラッグして、お気に入りの数小節をリピート。** 波形そのものがシークバー——クリックで即ジャンプ、波形／スペクトル表示の切替え、**ドラッグで好きな A–B 区間のループ再生**が可能です（`Esc` または外クリックで解除）。
- **どんな聴き方からでもそのまま投入。** Bilibili・YouTube の URL（スマホ共有文そのままでも OK）、音声・動画ファイルのドロップ、複数行まとめて一括検索、さらにタブやスピーカーの録音にも対応。
- **長い動画の BGM もまるごと曲リストに。** 「トラックリスト」に切り替えると、動画全体の使用曲をタイムスタンプ付きで一覧化します。
- **見つけた曲は二度と迷子にならない。** 取り込んだファイルも録音も見つけた原曲も、左サイドバーに静かに保存されます。

<br/>

---

<br/>

<h2 align="center" id="仕組みと開発者向け仕様">仕組みと開発者向け仕様</h2>

<p align="center">
  声や倍速の裏から曲を見つけ出す仕組みや、CLI・HTTP API・MCP 連携の詳細はこちらにまとめています。
</p>

<br/>

<details>
<summary><b>動作の仕組み・対応ソースと限界</b> &nbsp;—&nbsp; 並列検索、ローカル音響検証、正直な限界</summary>

<br/>

探索はクラウド曲庫・コミュニティ手がかり・手元のフォルダで並列実行し、最終照合は **100% ローカル** で完結します。

| レイヤー | ソース | 動作場所 | 得意分野 |
|---|---|---|---|
| **手元のローカル曲庫** | `+ ローカル曲庫を追加`（複数追加可） / `resona library add` | **100% ローカル** | ゲーム OST アルバム、所有する素材集、個人アーカイブ |
| **内蔵エンジン** | **Shazam**・**NetEase** *（純 Python・Node/Go 不要）*・**AudD** | クラウド | 洋楽・映画音楽に加え、**邦楽・アニソン・東方・ゲーム OST** |
| **拡張カタログ** | **ACRCloud** *（自身のキーを設定）* | クラウド | 商用／ロイヤリティフリー曲庫の補強＋**鼻歌検索** |
| **コミュニティ手がかり** | **YouTube 公式クレジット** / **Bilibili コメント・弾幕** | クラウド | 商用 DB 未収録のリップ音源、同人アレンジ、延長版 |
| **ローカル音響検証** | **120–5000 Hz 帯域通過 NCC ＋ 12 次元 Chroma** | **100% ローカル** | 誤判定を弾き、一致タイムスタンプ・倍速・カバーを確定 |

**音響前処理と 4 段階の判定：**
- `imageio-ffmpeg` 同梱（システム `ffmpeg` 不要）、L−R センターボーカル打ち消し、HPSS 調和分離、`0.90×–1.15×` 倍速走査、ローカル 5 fps STFT Chroma（`float16`）SQLite インデックス、48 バンド 2D Log-Mel スペクトログラムを搭載。
- **`VERIFIED_MASTER`**（原曲確定）・**`VERIFIED_MODIFIED`**（倍速／編集版原曲）・**`MELODY_MATCH`**（カバー／ライブ／リミックス）・**`CLUES_FOUND` / `UNIDENTIFIED`**（未確定）。

> **正直な限界：** ローカル未登録かつコメントにも無いマイナーな商用ストック音源（ACRCloud またはローカルフォルダ追加で大幅改善）、手がかりゼロの未公開音源、ACRCloud 未設定時の鼻歌、および DRM・ペイウォール・ログイン必須ストリームは対象外です。

</details>

<details>
<summary><b>CLI コマンド一覧</b> &nbsp;—&nbsp; 14 サブコマンド</summary>

```bash
# 単発特定（?t= タイムスタンプ・短縮 URL 自動対応）
resona "https://www.bilibili.com/video/BV1n14y1H7ao/"
resona "https://www.bilibili.com/video/BV1n14y1H7ao/" --range 0:00-0:44.5 --report ./report.md
resona ./clip.mp4 --json

# 動画全体のトラックリスト
resona tracklist "https://www.bilibili.com/video/BV1n14y1H7ao/" --step 45 --verify

# オフラインローカル参照ライブラリ
resona library add ~/Music/OST
resona library list
resona library search ./clip.wav
resona ./clip.mp4 --offline --library-dir ~/Music/OST

# サーバー・MCP・環境診断
resona ui
resona serve --host 0.0.0.0 --port 8765 --api-key "secret"
resona mcp
resona doctor
```

</details>

<details>
<summary><b>HTTP / SSE API ＆ ネイティブ MCP サーバー</b> &nbsp;—&nbsp; 7 ツール + Agent Skill</summary>

`resona serve` 起動後、`http://127.0.0.1:8765/docs` で OpenAPI ドキュメントを確認できます。主要エンドポイント：`/api/v1/identify`・`/batch`・`/tracklist`・`/verify`・`/upload`・`/jobs/{id}/events`（SSE `source_state` / `clip_ready`）・`/waveform`・`/track`・`/library/*`（リモート公開時は自動で `403` 保護）。

```json
{
  "mcpServers": {
    "resona": {
      "command": "resona",
      "args": ["mcp"]
    }
  }
}
```

`identify_bgm` / `batch_identify_bgm` / `tracklist_bgm` / `verify_bgm_candidate` / `mine_bilibili_music_clues` / `index_local_music_library` / `check_resona_environment` の **7 ツール**と汎用スキル [`skills/resona/SKILL.md`](skills/resona/SKILL.md) を同梱しています。

</details>

<details>
<summary><b>よくある質問とプライバシー</b> &nbsp;—&nbsp; ブラウザ録音・自動再生・保存先・セキュリティ</summary>

- **Safari で「システム音声」録音が使えないのは？**  
  Safari は `getDisplayMedia` の音声キャプチャに非対応です。**Chrome・Brave・Edge** で「音声を共有」にチェックを入れてください。
- **特定後に自動で音が出ないことがあります**  
  一致箇所へ頭出しして再生を試みますが、ブラウザの自動再生制限で止まった場合は再生ボタンが柔らかく点滅します。1 クリックで一致箇所から再生されます。
- **設定やキャッシュの保存先は？**  
  設定は `~/.config/resona/config.json`、履歴（`jobs.db`）・ローカル曲庫（`local_library.db`）・音声キャッシュは `~/.cache/resona/` に保存されます。
- **秘密鍵やローカルパスの保護は？**  
  `GET /api/v1/config` は秘密鍵を一切返却しません。`--host 0.0.0.0` のリモートモードではローカルパス指定やフォルダ選択 API が自動的に `403` で遮断されます。

</details>

<br/>

---

<p align="center">
  <sub>
    個人の楽曲発見・出典確認を目的としています。著作権保護された音源やプロプライエタリなバイナリは含みません。<br/>
    Inspired by <a href="https://github.com/Snoop2023/video-background-music-identification-skill">video-background-music-identification-skill</a> (<a href="THIRD_PARTY_NOTICES.txt">Notices</a>) &nbsp;·&nbsp;
    <a href="LICENSE">MIT License</a> &nbsp;·&nbsp;
    <a href="CHANGELOG.md">Changelog</a>
  </sub>
</p>
