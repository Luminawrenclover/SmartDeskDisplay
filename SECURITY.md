# Security Policy

## 部署安全建议

SmartDeskDisplay 默认设计为 **家庭局域网自部署**，请注意以下安全实践：

1. **保护敏感配置与数据库**：
   - 切勿将 `.env`、`data/smartdesk.db` 或 `server/persona_config.json` 提交到公开代码仓库，它们包含大模型 API Key、设备令牌与控制台密码哈希。
2. **设置强控制台密码**：
   - 首次启动引导向导时请设置强密码，并妥善保管。
3. **谨慎暴露至公网**：
   - 如需公网访问，请务必在服务端前配置支持 **HTTPS / WSS** 的反向代理（如 Nginx、Caddy 或 Cloudflare Tunnel），切勿将明文 HTTP 端口直接暴露到公网。
4. **可选的 iPhone 视觉操控插件**：
   - 视觉操控插件仅建议绑定在 `127.0.0.1` 上运行，并启用共享令牌认证；对涉及发送消息或支付等敏感操作，请保留二次确认保护机制。

## 漏洞反馈

如果你发现了安全漏洞（例如鉴权绕过、令牌泄漏、命令注入或路径遍历等）：

- **请勿直接在公开 Issue 中披露未修复的漏洞利用细节。**
- 请通过 GitHub 仓库的 **Security → Advisories → Report a vulnerability**（Private Vulnerability Reporting）私下提交，或先发起无敏感细节的联系说明。
- 我们在确认问题后会尽快定位修复并发布新版本。
