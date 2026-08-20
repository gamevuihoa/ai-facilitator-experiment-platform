# AIファシリテーター実験システム

[English README](README_EN.md)

卒業研究「AIファシリテーターの振る舞いがグループコミュニケーションに与える影響」で開発した、Web上のグループディスカッション実験システムである。

## 概要

本システムは、タスク指向型のグループディスカッションにおいて、人間のみ条件とAIファシリテーター条件を比較するために使用した。参加者はブラウザからA・B・Cとして参加し、二つのラウンドで初期意見、チャット、共有最終回答、事後意見、アンケートに回答する。

AI条件では、同一のLLMを二つの役割に分けて使用する。

1. `Intervention Judge`が、発言するか、誰に答えるか、介入タイプを判断する。
2. `Response Generator`が、実際に表示するAI Cの発言内容を生成する。

## 主な機能

- 二つのラウンドを持つ実験グループの作成
- A・B・C用の招待コードと同意確認
- WebSocketを用いたリアルタイムチャット
- 人間のみ条件とAIファシリテーター条件
- 共有最終回答と参加者による確認
- 初期意見、事後意見、アンケートの記録
- 管理者用のモニターとAIログ
- JSON、CSV、summary JSONの自動保存
- test/mainデータの分類とカウンターバランス

## システム構成

- Frontend: React, TypeScript, Vite
- Backend: Python, FastAPI
- Realtime communication: WebSocket
- Database: SQLite
- AI API: OpenAI API

## 必要な環境

- Python 3.10以上
- Node.js 20以上
- npm
- OpenAI API key

## セットアップ

### 1. Backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

ルートディレクトリで次のスクリプトを実行し、OpenAI API keyと管理者アカウントを設定する。

```powershell
.\configure-openai.ps1
```

または、`backend/.env.example`を参考に`backend/.env`を作成する。

### 2. Frontend

```powershell
cd frontend
npm install
```

## 起動方法

開発環境では、ルートディレクトリから次を実行する。

```powershell
.\start-dev.bat
```

- Frontend: `http://localhost:5173`
- Backend: `http://localhost:8100`

LAN上で使用する場合は、次を実行する。

```powershell
.\start-lan.bat
```

## テスト

```powershell
cd backend
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

```powershell
cd frontend
npm test
npm run lint
npm run build
```

## データと秘密情報

このリポジトリには、実験参加者のデータ、チャットログ、アンケート回答、データベース、エクスポートファイル、API keyを含めていない。実行時に作成される`backend/data/`、`data/`および`backend/.env`はGitの管理対象外である。

## 注意

本リポジトリは、研究で使用した実験システムのソースコードを公開するためのものである。収集済みの研究データは公開しない。
