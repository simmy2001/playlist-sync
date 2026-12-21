# playlist-sync

把 Navidrome 的歌单镜像同步到飞牛音乐（fnOS「音乐」/ trim.music）。
Navidrome 为准；飞牛里自建的歌单不会被接管，重名时镜像歌单自动加
后缀 ` (navidrome)`。

零第三方依赖（Python 标准库），Docker 部署，配置全走环境变量，
密码可在 Compose 环境变量里填，或从挂载的 keys 文件读取（环境变量优先）。

## 架构

```
Navidrome ──Subsonic API──▶ playlist-sync ──/music/api/v1──▶ 飞牛音乐
(getPlaylists/getPlaylist)   多级匹配曲目      (建歌单/加歌/删歌)
                                  │
                                  ├─ data/state.json    已建镜像歌单登记（按飞牛账号隔离）
                                  └─ data/unmatched.txt 未匹配清单
```

曲目匹配多级（两边共用同一音乐库时第一级基本全中）：

1. 文件路径尾部（容忍挂载前缀不同，如 `/vol1/music/...` vs `/mnt/...`）
2. 标题 + 艺术家（归一化、主标题截断）
3. 标题 + 时长（±2 秒）
4. 宽松标题 + 时长（去标点/空格/大小写、全半角，不看艺术家——
   合辑在一边标「群星/Various Artists」、另一边是具体歌手时靠这级）
5. 文件名尾（basename 去扩展名和碟号-曲号前缀，如 `01-04 - 歌名.m4a`）
6. 宽松标题 + 艺术家包含关系（feat/合唱拆分）

后三级不猜：候选多于一首记 `ambiguous` 进未匹配清单，时长差 >2 秒不配。
日志 `levels={...}` 会标明每首命中的层级。

未匹配的歌不静默丢弃，逐首打进容器日志，也逐行写进 `data/unmatched.txt`。

## 安装（fnOS）

1. 下载本仓库 zip 解压（或 `git clone`），放到 fnOS 的一个目录，
   例如 `/vol1/1000/docker/playlist-sync/`，保证 `docker-compose.yml`、
   `Dockerfile`、`sync.py` 在同一层。
2. 在该目录下建 `keys/` 和 `data/` 两个文件夹。
3. 填密码（二选一，环境变量非空时优先用环境变量）：

   - **界面填（推荐，不用敲终端）**：fnOS Docker → Compose → 新增项目，
     路径选该目录；创建后点编辑项目 → 环境变量，把 Navidrome 密码填到
     `NAVIDROME_PASS`、飞牛密码填到 `FNOS_PASS`，保存后启动。
     密码只存在你自己的 fnOS 上，不要填进公开仓库的 compose。
   - **文件填**：在 fnOS 终端（bash）里写密码文件，输入不回显：

     ```bash
     cd /vol1/1000/docker/playlist-sync
     mkdir -p keys data
     read -s -p "Navidrome pass: " p; printf %s "$p" > keys/navidrome_pass; echo
     read -s -p "fnOS pass: " p; printf %s "$p" > keys/fnos_pass; echo
     chmod 600 keys/*
     ```

4. 编辑 `docker-compose.yml`：填两个用户名。`NAVIDROME_URL` /
   `FNOS_URL` 默认用 `host.docker.internal` 指同机宿主机，不用填
   局域网 IP；Navidrome / fnOS 不在本机时再换成实际地址。
   `DRY_RUN` 先保持 `"1"`。
5. 启动项目（界面启动，或终端执行 `docker compose up -d --build`）。
6. 看容器日志：dry-run 只报告每个歌单的匹配数和未匹配清单，
   不写飞牛音乐。确认匹配率没问题后，把 `DRY_RUN` 改成 `"0"` 并**重新创建项目**
   （只重启容器不应用新环境变量），正式镜像。日志首行会打印
   `mode: DRY_RUN=...`，每歌单有 created/added/removed/verify 行；
   只有匹配行没有写入行 = 还在 dry-run。之后按 `INTERVAL`（默认 6 小时）自动同步。

## 配置

| 环境变量 | 说明 | 默认 |
|---|---|---|
| `NAVIDROME_URL` | Navidrome 地址 | 必填 |
| `NAVIDROME_USER` | Navidrome 用户名 | 必填 |
| `NAVIDROME_PASS` | Navidrome 密码（界面环境变量填，非空优先） | 空 |
| `NAVIDROME_PASS_FILE` | Navidrome 密码文件路径（环境变量为空时用） | `/keys/navidrome_pass` |
| `FNOS_URL` | fnOS Web 地址（不带 `/music`） | 必填 |
| `FNOS_USER` | 飞牛账号（歌单建在这个账号下） | 必填 |
| `FNOS_PASS` | 飞牛密码（界面环境变量填，非空优先） | 空 |
| `FNOS_PASS_FILE` | 飞牛密码文件路径（环境变量为空时用） | `/keys/fnos_pass` |
| `FNOS_TOKEN` | 可选备选：浏览器 music-token，填了跳过密码登录 | 空 |
| `FNOS_TOKEN_FILE` | 可选备选：music-token 文件，设置后跳过密码登录 | 空 |
| `INTERVAL` | 同步间隔秒数，0 = 只跑一次 | `21600` |
| `PLAYLISTS` | 只同步这些歌单（逗号分隔），空 = 全部 | 空 |
| `DRY_RUN` | 1 = 只报告不写入 | `0`（compose 里预设 1） |
| `MIRROR_ORDER` | 1 = 顺序也镜像（不一致整单重写） | `0` |
| `NAME_SUFFIX` | 与飞牛自建歌单重名时的后缀 | ` (navidrome)` |
| `FNOS_API_BASE` | 飞牛音乐 API 基址 | `/music/api/v1` |
| `FNOS_AUTHX_SALT` / `FNOS_AUTHX_API_KEY` | 登录签名常量（版本变更时覆盖） | 内置公开值 |

手动跑一次：`docker compose run --rm playlist-sync --once --dry-run`

## 在线更新

- 本地构建方式（compose 默认 `build: .`）：`git pull` 或重新下载 zip
  覆盖代码文件（保留 `keys/`、`data/` 和你改过的 compose），然后
  `docker compose up -d --build`。
- GHCR 镜像方式：仓库的 GitHub Actions 会把镜像推到
  `ghcr.io/simmy2001/playlist-sync:latest`。把 compose 里的 `build: .`
  注释掉、启用 `image:` 行后，更新只需
  `docker compose pull && docker compose up -d`。
  注意：GHCR 包默认是私有的，首次发布后需在 GitHub 包设置里改成公开，
  否则拉取需要登录。

## 已知限制

- 飞牛音乐 API 是非官方接口（社区项目
  [dtapps/fnmusic-sync](https://github.com/dtapps/fnmusic-sync)、
  [javycoder/fnos_music_ext](https://github.com/javycoder/fnos_music_ext)
  逆向整理），fnOS / 飞牛音乐升级后端点或登录签名可能变化。
- 登录以 `FNOS_USER` / `FNOS_PASS` 密码登录为主：trim.music 要求密码传
  SHA-256 hex（社区项目 qingjian-music / MusicCopilot 真机实测），
  代码已自动处理。报 `code=120001 unauthorized` 时先确认填的是
  **飞牛音乐应用内账号**的密码——飞牛音乐是独立账号体系，应用内密码
  可能与 NAS 系统密码不同，在飞牛音乐用户设置里确认/重置。
  密码登录实在不行时备选 `FNOS_TOKEN`：浏览器登录飞牛音乐后，
  F12 → 应用 → Cookie 里复制 `music-token` 的值填入（过期需重复制）。
- `playlist/detail` 返回曲目的字段名在不同版本不一致，代码已兼容
  `trackGUIDs` / `tracks` / `list` / `trackList` 四种。
- add-track 是追加语义：默认只增删、不对齐顺序；
  需要严格顺序时开 `MIRROR_ORDER=1`（整单删了重加）。
- 安全护栏：飞牛曲库返回 0 首时整轮中止、不写入；某歌单有歌但 0 匹配时
  跳过该歌单的写入（不清空已有镜像），未匹配原因看 `data/unmatched.txt`。
- Navidrome 里删除的歌单不会同步删除飞牛里的镜像（只增不删歌单本身），
  需要时手动删。
- 歌单封面不做同步，镜像歌单用飞牛默认封面。

## License

MIT
