"""统一资产核心包。

实现分布在子模块，请按需显式导入，避免在包 ``__init__`` 中聚合导入（防止 models ↔ reconcile 循环依赖）：

- ``constants``：领域常量
- ``sources``：``SourceRecord`` 与来源迭代
- ``reconcile``：归集写库
- ``read``：查询
- ``dispatch`` / ``trigger``：派发与手动触发
"""