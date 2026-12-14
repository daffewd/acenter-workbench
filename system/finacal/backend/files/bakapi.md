除了 `akshare`，可用的免费数据源还挺多的，我在下面整理了主流的 Python 库和 REST API 供你参考。核心建议是：**不要依赖单一数据源，至少准备一个备用方案**，尤其是免费方案随时可能失效。

我先把它们的主要区别整理成一个表格，方便你快速对比。下面提到的“日调用量限制”，指的是通过 API Key 方式调用的请求次数；Python 库通常没有这个限制，速度会更快。

### 📊 Python库 vs REST API 核心对比

| 数据源类型 | 推荐方案 | 速度 | 稳定性 | 上手难度 | 覆盖范围 | 积分/限制 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Python库** | **akshare**<br>**baostock**<br>**efinance**<br>**tushare** | **非常快**<br>（本地处理） | 中<br>（依赖源站） | **低**<br>（pandas直接集成） | **广**<br>（A/港/美/期货） | **免费无限制**<br>（个别除外） |
| **REST API** | **yfinance**<br>**新浪/腾讯 API**<br>**iTick**<br>**Alpha Vantage** | 快 | 中 | 中 | 中/广 | **有限制**<br>（日调用量） |

简单来说：Python库更适合本地爬取分析，开发快、成本低；REST API跨语言方便，适合需要远程调用或构建Web服务。

### 🚀 核心备选方案（快速上手指南）

这是几个主流的数据源，非常适合作为快速上手的首选：

*   **akshare**: 开源社区最活跃、覆盖面最广的Python库，数据接口最多，但对金融知识有一定要求，返回数据有时需要自己清洗。
*   **baostock**: 上手最简单，无需注册安装即用。完全免费开源，专注A股，数据稳定复权完整。
*   **yfinance**: 真正的“全球市场”，免费无需认证。能通过一行Python代码获取全球股票数据，含财务报表，适合需要全球资产配置的项目。
*   **tushare**: 数据质量高且标准化，市场数据“正规军”。免费版每日200次基础调用，高级功能需积分。建议作为数据准确性要求高的备用，日常用其他更快更免费的方案。
*   **efinance**: 国内行情速度极快，专注A股/港股/美股等核心市场实时数据。适合对行情速度要求极高的量化策略，但覆盖面相对聚焦。

### 💡 各市场专属推荐

如果为了某个特定市场的数据进行优化，可以参考下面的推荐：

*   **A股量化首选**：`baostock`（日频历史数据）+ `efinance`（高频实时数据），`tushare` 作为财务数据补充。
*   **港股/美股首选**：`yfinance`。无需注册即可获取全球主要市场数据，对于个人项目来说覆盖度足够。
*   **期货/现货数据**：`akshare` 和 `efinance` 都有相关数据模块。
*   **REST API 全局备用**: [**新浪财经API**](https://hq.sinajs.cn/list=sh600519) 和 [**腾讯财经API**](https://web.ifzq.gtimg.cn/appstock/app/fqkline/get) 可提供一定的实时行情，[**iTick API**](https://api.itick.org/) 提供长期免费的股票/外汇/加密货币实时报价。付费API（如 Tiingo、Alpha Vantage）虽有限制但数据质量高，适合需要更多调用次数的场景。

### ⚠️ 关于数据延迟的提醒

免费数据源的实时性通常会有一定程度的延迟，可能无法和付费服务的水平相比。你可以通过在管理后台配置多个数据源来应对，当主数据源失效时能快速切换，保证看板的数据稳定。

此外，像 `pytdx`（通达信协议）、`easytrader`、`gildata` 等也可以作为后续进阶选择。

如果你想了解某个特定数据源更详细的接入方法或示例代码，可以随时告诉我。

考虑到个人项目快速落地的需求，我梳理了这批金融数据API的公开资料。开源Python库普遍没有传统意义上的“官网”，我将它们的Github或文档页统一整理如下。

### 🚀 开源Python库
*   **akshare**: 开源Python财经数据接口库。
    *   📚 **文档**: [https://akshare.akfamily.xyz/](https://akshare.akfamily.xyz/)
    *   💻 **源码**: [https://github.com/akfamily/akshare](https://github.com/akfamily/akshare)
*   **baostock（证券宝）**: 免费、开源的证券数据平台。
    *   🌐 **官网**: [https://www.baostock.com/](https://www.baostock.com/)
*   **efinance**: 专注A股/港美股的Python数据工具，基于东方财富API。
    *   💻 **源码**: [https://github.com/Micro-sheep/efinance](https://github.com/Micro-sheep/efinance)
    *   📦 **PyPI**: [https://pypi.org/project/efinance/](https://pypi.org/project/efinance/)
*   **tushare**: 免费、开源的金融大数据社区，需注册获取token。
    *   🌐 **主站**: [https://tushare.pro](https://tushare.pro)
    *   🔗 **旧站**: [http://tushare.org/](http://tushare.org/)
*   **yfinance**: 开源Python工具，通过雅虎财经API获取全球市场数据。
    *   💻 **源码**: [https://github.com/ranaroussi/yfinance](https://github.com/ranaroussi/yfinance)
*   **pytdx**: 纯Python实现的通达信行情数据接口，无需动态链接库。
    *   📚 **文档**: [https://pytdx-docs.readthedocs.io/](https://pytdx-docs.readthedocs.io/)
*   **easytrader**: 进行中国股票程序化交易的Python工具。
    *   📚 **文档**: [https://easytrader.readthedocs.io/](https://easytrader.readthedocs.io/)

### 🌐 REST API服务
*   **新浪财经API**: 提供A股/港股等实时行情，非官方公开，需注意合规风险。
    *   🌐 **数据源**: [https://finance.sina.com.cn/](https://finance.sina.com.cn/)
*   **腾讯财经API**: 未提供官方公开文档，调用现网接口即可获取行情。
    *   🌐 **数据源**: [https://finance.qq.com/](https://finance.qq.com/)
*   **iTick**: 提供外汇、股票、加密货币等实时和历史数据的API平台，有免费套餐。
    *   🌐 **官网**: [https://www.itick.org/](https://www.itick.org/)
*   **gildata（恒生聚源）**: 机构级金融数据服务商，但API主要面向企业，个人获取可能有门槛。
    *   🌐 **官网**: [https://www.gildata.com/](https://www.gildata.com/)

这些链接应该能帮您快速找到所需的资料和开发资源。如果在配置或使用过程中遇到其他问题，随时可以再问我。

