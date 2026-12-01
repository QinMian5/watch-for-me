# 开发与测试

中文 | [English](development.en.md) · [返回 README](../README.md)

## 目录结构

两个对外的 skill 从 `media-shared` 加载共用资源。所有需要的资源都在 `skills/` 下，沿用 [Nature 的共享包布局](https://github.com/Yuan1z0825/nature-skills/tree/main/skills/nature-shared)：

```text
skills/
├── setup-watch-for-me/
├── watch-for-me/
└── media-shared/
    ├── SKILL.md
    ├── manifest.yaml
    ├── agents/openai.yaml
    ├── media-source-map/
    ├── media-transcription/
    ├── media-render/
    └── references/
```

三个同级目录要一起安装，复制到项目的 `.agents/skills/` 时也一样。`media-shared` 提供另外两个 skill 的依赖，不单独使用。它的 `media-source-map` 模块构建共用的原文底稿（Media Source Map）；`media-transcription` 准备音频、在本地跑转写和说话人识别，并对齐时间戳；`media-render` 校验输出文件夹（Media Bundle），生成阅读副本和阅读页（Media Page）。每个 skill 先加载自己的 manifest 和通用说明，再按当前任务加载需要的参考文档。关键帧（Visual Evidence）的检查只针对视频；笔记按哪种内容类型（Reading Type）组织，和文件格式无关。

## 在线来源平台

在线视频按来源平台（Source Platform）分流。`media-source-map/manifest.yaml` 的 `source_platform` 轴把域名对应到 `fragments/platform/` 下的平台指南（Platform Guide）。命中时 agent 只读这份指南，没命中就读通用的 `fragments/source/online-video.md`。每份平台指南都是自包含的：标题、元数据、字幕和原片获取都写全，不需要再参考别的获取文档，原因见 [ADR-0006](adr/0006-self-contained-platform-guides-with-shared-acquisition.md)。

具体请求统一由 `scripts/acquire_online_media.py` 执行。指南只规定按什么顺序尝试哪几种方式（`cookie`、`anonymous`、`anonymous-chunked`），以及每种失败类型之后怎么做。原片要通过流、时长和完整解码三项检查才算取到。每次运行都追加到工作目录的 `acquisition.json`，记录里不写 Cookie，也不写带签名的媒体地址。关键帧由 `scripts/extract_frames.py` 用 static-ffmpeg 写成 WebP。

新增一个平台的步骤：

1. 在 `fragments/platform/` 下加一份自包含指南。
2. 在 `source_platform` 轴里登记它的域名。
3. 修改通用步骤时，同步修改每份平台指南。

## 运行测试

测试放在仓库根目录的 `tests/` 下，不随 skill 安装。开发环境由 `pyproject.toml` 定义，用 uv 管理：

```bash
uv sync
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run python -m unittest discover -s tests/media-source-map
uv run python -m unittest discover -s tests/media-transcription
uv run python -m unittest discover -s tests/media-render
uv run python -m unittest discover -s tests/setup-watch-for-me
uv run python -m unittest discover -s tests/installation
```

ty 和 ruff 按 Python 3.12 检查：skill 脚本在 setup 准备的运行环境里执行，其中固定的最低版本是 3.12。torch、pyannote、faster-whisper 和 huggingface_hub 装在 setup 准备的独立环境里，不在开发环境中。

这些测试检查校验、适配器、渲染，以及装好的 skill 能否找到依赖。它们不下载模型，也不衡量转写和说话人识别的质量。它们同样不驱动浏览器：页面交互要对照 [阅读页验收清单](../tests/media-render/page-acceptance.md)（英文）手动检查。setup 会检查实际的运行环境；处理一个录音时，覆盖范围、翻译和说话人归属要对照原始来源核对。
