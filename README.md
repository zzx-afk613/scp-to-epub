# SCP to iReader

把 SCP Foundation / Wikidot 页面转换成适合电纸书阅读的 EPUB 文件，重点照顾 iReader Neo3 这类半开放阅读器。

这个工具的目标不是批量搬运 SCP 内容，而是让读者把自己想看的页面转换成离线阅读文件，尽量保留网页端的正文、图片、表格、引用块和基础排版。

## 功能

- 从 SCP 英文站、中文站或其他 Wikidot 页面生成 EPUB
- 可同时生成单文件 HTML 作为预览或备用
- 支持图片和 CSS 资源打包
- 支持多 URL 合并成一本书
- 支持自动发现同一作品下的 `offset` / `iter...` 迭代分页
- 不依赖 pip 包，只使用 Python 标准库

## 环境

- Python 3.9 或更新版本
- Windows / macOS / Linux 均可

## 快速开始

```powershell
python .\scp_to_ireader.py "https://scp-wiki-cn.wikidot.com/scp-cn-3798" --auto-pages --format epub -o .\output
```

生成的 EPUB 会出现在 `output` 文件夹里。

## 常用命令

生成 EPUB 和 HTML：

```powershell
python .\scp_to_ireader.py "https://scp-wiki.wikidot.com/scp-173"
```

只生成 EPUB：

```powershell
python .\scp_to_ireader.py "https://scp-wiki.wikidot.com/scp-173" --format epub
```

指定输出目录：

```powershell
python .\scp_to_ireader.py "https://scp-wiki.wikidot.com/scp-173" --format epub -o .\books
```

使用简洁样式，跳过网站 CSS：

```powershell
python .\scp_to_ireader.py "https://scp-wiki.wikidot.com/scp-173" --no-site-css --format epub
```

## 自动发现迭代分页

很多 SCP 作品有隐藏或分页式迭代页面，例如：

```text
https://scp-wiki-cn.wikidot.com/carcar
https://scp-wiki-cn.wikidot.com/carcar/offset/1/iter2_limit/1
```

平时建议默认使用：

```powershell
python .\scp_to_ireader.py "文章首页URL" --auto-pages --format epub -o .\output
```

`--auto-pages` 会从正文里的链接出发，只跟进同一作品根路径下带有 `offset` / `iter...` 痕迹的页面。竞赛底部指向下一篇作品的链接通常是另一个页面 slug，不会被合并进当前书。

日志示例：

```text
[auto] discovered 1 page(s)
```

表示普通单页。

```text
[auto] discovered 3 page(s)
```

表示自动发现并合并了 3 页。

## 手动合并分页

如果你已经知道页面顺序，也可以手动合并：

```powershell
python .\scp_to_ireader.py `
  "https://scp-wiki-cn.wikidot.com/scp-cn-3798" `
  "https://scp-wiki-cn.wikidot.com/scp-cn-3798/offset/1" `
  "https://scp-wiki-cn.wikidot.com/scp-cn-3798/offset/2" `
  --merge --format epub -o .\output
```

或者使用标准 offset 页数：

```powershell
python .\scp_to_ireader.py "https://scp-wiki-cn.wikidot.com/scp-cn-3798" --offset-pages 3 --format epub -o .\output
```

## 传到 iReader Neo3

1. 用 USB 连接 iReader Neo3。
2. 把生成的 `*.epub` 放到设备的 `Books`、`Documents` 或你平时导入电子书的目录。
3. 在设备书架里刷新或导入。

## 已知限制

- EPUB 不会执行网页 JavaScript。
- 依赖脚本生成的隐藏内容可能无法抓取。
- 极复杂的网页布局、动画、折叠模块无法完全等同浏览器阅读。
- 如果图片或 CSS 被网站 SSL、反爬或临时网络问题挡住，程序会跳过对应资源并继续生成 EPUB。

## 版权与许可提醒

本仓库只提供转换工具，不附带真实 SCP 文章内容。

SCP Wiki 内容通常采用 Creative Commons Attribution-ShareAlike 3.0 License。使用或分发转换后的 EPUB 时，请遵守原页面的署名、相同方式共享和相关媒体授权要求。

工具代码本身使用 MIT License。
