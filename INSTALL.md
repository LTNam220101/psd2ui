# Cài psd2ui và skill trên máy mới

Skill gọi CLI qua đường dẫn cố định `~/Desktop/DEF`, nên clone đúng chỗ đó.

## 1. Yêu cầu

- macOS, [uv](https://docs.astral.sh/uv/) (`brew install uv`), Git
- Google Chrome (verify chạy bằng Chrome; không có thì `uv run playwright install chromium`)
- Adobe Photoshop, để render PSD chính xác từng pixel. Không có Photoshop thì thêm `--renderer psd-tools`, kết quả kém chính xác hơn.
- Một agent: Claude Code (skill) hoặc omp. Worker `ui-worker` chạy model Sonnet.
- Project React của event có script `generate-css` và `px2res` (template FCM).

## 2. Cài psd2ui

```bash
git clone git@git.ved.vn:thainam.luong/auto-ui.git ~/Desktop/DEF     # hoặc https://github.com/LTNam220101/psd2ui.git
cd ~/Desktop/DEF && uv sync
uv run --project ~/Desktop/DEF psd2ui --help                           # kiểm tra
```

Lần render đầu tiên macOS hỏi quyền cho terminal điều khiển Photoshop: chọn Allow
(System Settings › Privacy & Security › Automation).

## 3. Cài skill

Dùng symlink để `git pull` là skill cập nhật theo.

```bash
mkdir -p ~/.claude/skills ~/.omp/agent/agents
for s in create-ui create-ui-figma implement-api; do
  ln -sfn ~/Desktop/DEF/skill/$s ~/.claude/skills/$s
done
ln -sf ~/Desktop/DEF/skill/omp-agents/ui-worker.md ~/.omp/agent/agents/ui-worker.md
```

Dùng Claude Code mà không dùng omp: copy `ui-worker.md` vào `~/.claude/agents/` (tạo thư mục nếu chưa có) và sửa dòng `model:` cho đúng tên model Sonnet của Claude Code.

Skill `create-requirement` (viết REQUIREMENT.md từ Sheets/Figma) nằm ngoài repo này.

## 4. Figma (chỉ cho `create-ui-figma`)

Thêm Figma MCP: `claude mcp add --transport http figma https://mcp.figma.com/mcp`, rồi `/mcp` → Authenticate. Với omp, thêm server `figma` cùng URL vào `~/.omp/agent/mcp.json` và đăng nhập.

## 5. Kiểm tra nhanh

```bash
cd ~/Desktop/DEF && uv run --group dev pytest -q      # 127 test, vài giây
```

Rồi trong project của event, mở agent và nói: "dùng create-ui với file `<đường dẫn>.psd`". Skill tự chạy các bước còn lại.

## Cập nhật

```bash
cd ~/Desktop/DEF && git pull && uv sync
```

## API mode (không bắt buộc)

Chạy không cần agent: thêm `--model provider:model-id` kèm `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` hoặc `OPENAI_API_KEY`. Chi tiết trong [README.md](README.md#setup).
