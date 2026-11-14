# 部署

完整功能推荐直接运行本地 Python 服务，见项目根目录 README。浏览器界面通过 HTTP 控制下载进程；文件写入运行下载服务的机器。远程服务器上的路径不会自动映射到访问者的电脑。

## Docker：手动媒体链接模式

镜像包含 Python 和 FFmpeg，支持批量媒体链接、队列、并发、暂停、续传及持久化。容器没有桌面浏览器，因此不提供可见的微信扫码或课程页登录窗口；请在自己的浏览器完成官方登录，再导入当前有权播放的媒体地址及 Referer。需要自动解析课程页时，使用本地桌面部署。

在项目根目录执行：

```bash
mkdir -p "课程下载/Web"
export XET_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
docker compose -f deploy/compose.yaml up --build -d
```

打开 `http://127.0.0.1:8765`，在连接设置中填写同一个 `XET_API_TOKEN`。请将令牌保存在自己的密码管理器中；后续重建容器仍需提供它。

- 下载目录默认映射到项目的 `课程下载/Web`。首次启动前设置 `XET_DOWNLOAD_DIR=/绝对路径/下载目录` 可更换宿主机目录。
- 界面中的容器内目录应保留 `/downloads`，在其下创建子目录才会写入上述宿主机挂载。
- 任务数据库保存在 `task-data` Docker 卷。`docker compose down` 保留任务，添加 `-v` 会删除数据库卷。
- Linux 宿主机的下载目录需允许容器 UID 1000 写入，可自行调整目录所有者；macOS/Windows 需允许 Docker 访问该目录。
- 默认只将端口发布到宿主机回环地址。访问局域网或互联网的部署应使用 HTTPS 代理，并保留 API 令牌。

## Cloudflare Pages：托管前端

`webapp/static` 是无构建依赖的静态网站，可以直接上传到 Pages。后台下载服务继续在本机、NAS 或服务器运行；Pages 不执行此项目的 Python/FFmpeg 进程，也不直接写访问者的磁盘。[Cloudflare 静态 HTML 部署文档](https://developers.cloudflare.com/pages/framework-guides/deploy-anything/)

可在 Cloudflare 控制台使用 Direct Upload 上传 `webapp/static` 目录，或在项目根目录执行：

```bash
npx wrangler@4 login
npx wrangler@4 pages deploy webapp/static --project-name xiaoe-downloader-web
```

`deploy/wrangler.jsonc` 提供对应的 Wrangler 配置。也可以进入 `deploy` 目录后运行 `npx wrangler@4 pages deploy`，它会读取其中相对路径 `../webapp/static`；请先将配置中的项目名改为自己账户中的名称。Git 集成时在控制台选择项目根目录、构建命令留空、输出目录 `webapp/static`。

### 让 Pages 连接下载服务

推荐给下载服务配置 Cloudflare Tunnel 的 HTTPS 地址，例如 `https://downloads.example.com`，并只允许实际 Pages 域名跨域访问。在启动服务的终端设置：

```bash
export XET_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export XET_ALLOWED_ORIGINS="https://xiaoe-downloader-web.pages.dev"
python3 -m webapp.server --host 127.0.0.1 --port 8765
```

然后按照 [Cloudflare Tunnel 官方指南](https://developers.cloudflare.com/tunnel/get-started/)创建隧道，将应用路由到 `http://127.0.0.1:8765`。在 Pages 的连接设置中填写 HTTPS 服务地址与 API 令牌。使用自定义前端域名时，将它加入 `XET_ALLOWED_ORIGINS`，多个域名以逗号分隔。

临时验证可以使用以下命令，随后把输出的 HTTPS 地址填到前端：

```bash
cloudflared tunnel --url http://127.0.0.1:8765
```

Quick Tunnel 域名每次重启可能变化，没有可用性保证，适用于测试。请保留上述 API 令牌保护。[Quick Tunnel 官方说明](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)

也可以直接打开隧道地址访问后端自带的同源控制台，此时无需另建 Pages 站点。先在本机打开控制台配置服务令牌；在远程地址首次访问时也需填写同一令牌。

HTTPS Pages 页面直连 `http://127.0.0.1` 可能受到浏览器本地网络权限、跨域或安全上下文策略限制。遇到此情况使用 HTTPS Tunnel，或直接访问本地同源页面。

## 为什么不是把整个下载器放进 Worker

当前服务需要长期保存分片、SQLite 数据库、运行本地 FFmpeg，并写入用户选择的目录。Workers 的虚拟文件系统是内存文件系统，可写 `/tmp` 仅属于当前请求，且计入 isolate 内存限制；它不能提供本项目所需的本地持久目录。因此该版本提供“CF 前端/入口 + 本地下载服务”的部署方式。[Workers 文件系统](https://developers.cloudflare.com/workers/runtime-apis/nodejs/fs/)、[Workers 资源限制](https://developers.cloudflare.com/workers/platform/limits/)

上述文件已准备好供部署，未创建 Cloudflare 站点、隧道或云端资源。
