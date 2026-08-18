# Minimal ChatKit Web

这个目录只包含最小 ChatKit 前端工程：

- React + `@openai/chatkit-react` 提供聊天界面；
- Vite 将 `/chatkit` 代理到现有 `app/` 后端的 `8001` 端口。

后端实现位于 `app/chatkit/`，HTTP 路由位于
`app/api/routes/chatkit.py`。它复用现有 `AgentRuntime`、`app/agents/client.py`
和根目录 `.env`。密钥不会发送给浏览器；会话保存在后端内存中，进程重启后会清空。
ChatKit 内置 history panel 已启用，可在新聊天和历史线程之间切换，并支持重命名和删除。

## 开发模式

在项目根目录启动现有后端服务：

```powershell
uv run uvicorn main:app --reload --port 8001
```

在另一个终端启动前端：

```powershell
cd web
npm install
npm run dev
```

然后打开 <http://127.0.0.1:5173>。

这是本地最小示例。生产环境至少需要替换内存 Store、接入真实用户认证，
并由后端为每位用户传递稳定且唯一的用户 ID。
