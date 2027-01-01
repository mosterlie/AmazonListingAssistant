"""
SQLite 数据库初始化与访问层
"""
import sys
import sqlite3
import json
from typing import Dict, Any, List, Optional
from server.config import DB_PATH, DB_AGENT_TOKEN

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


def get_db_connection() -> sqlite3.Connection:
    """获取 SQLite 连接并配置行字典解析

    timeout=30: 后台自动化线程写库持锁时, 前台请求等待锁上限从默认 5s 提升到 30s;
    WAL 模式: 读写不互斥, 后台写入不再阻塞前台页面查询。
    """
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    return conn


def init_db():
    """初始化数据库表结构"""
    conn = get_db_connection()
    cursor = conn.cursor()

    # 0. 精简版父子 SKU 单表商品结构 (Single-Table Hierarchy)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS product_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        is_parent INTEGER NOT NULL DEFAULT 0,
        parent_sku TEXT NOT NULL,
        sku TEXT NOT NULL UNIQUE,
        store_account TEXT DEFAULT '',
        brand TEXT DEFAULT '',
        title TEXT DEFAULT '',
        sale_type TEXT DEFAULT 'variation',
        model_number TEXT DEFAULT '',
        model_name TEXT DEFAULT '',
        product_identifier TEXT DEFAULT '',
        title_translation TEXT DEFAULT '',
        identifier_translation TEXT DEFAULT '',
        item_length REAL DEFAULT 0,
        item_width REAL DEFAULT 0,
        item_height REAL DEFAULT 0,
        item_dim_unit TEXT DEFAULT 'cm',
        package_length REAL DEFAULT 0,
        package_width REAL DEFAULT 0,
        package_height REAL DEFAULT 0,
        package_dim_unit TEXT DEFAULT 'cm',
        package_weight REAL DEFAULT 0,
        package_weight_unit TEXT DEFAULT 'kg',
        main_image TEXT DEFAULT '',
        extra_images_json TEXT DEFAULT '[]',
        variation_theme TEXT DEFAULT '',
        color_options_json TEXT DEFAULT '[]',
        size_options_json TEXT DEFAULT '[]',
        variant_image_dimension TEXT DEFAULT 'color',
        variant_dimension_images_json TEXT DEFAULT '{}',
        variant_image TEXT DEFAULT '',
        color TEXT DEFAULT '',
        size TEXT DEFAULT '',
        length_cm REAL DEFAULT 0,
        width_cm REAL DEFAULT 0,
        height_cm REAL DEFAULT 0,
        weight_kg REAL DEFAULT 0,
        purchase_price REAL DEFAULT 0,
        profit_coefficient REAL DEFAULT 1.0,
        shipping_channel TEXT DEFAULT '',
        price_jpy REAL DEFAULT 0,
        quantity INTEGER DEFAULT 0,
        ean TEXT DEFAULT '',
        description TEXT DEFAULT '',
        bullet_points_json TEXT DEFAULT '[]',
        chinese_translations_json TEXT DEFAULT '[]',
        fulfillment_channel TEXT DEFAULT 'FBM',
        search_terms TEXT DEFAULT '',
        amazon_link TEXT DEFAULT '',
        source_link TEXT DEFAULT '',
        status TEXT DEFAULT 'draft',
        created_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_items_parent_sku ON product_items(parent_sku);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_items_is_parent ON product_items(is_parent);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_items_created_by ON product_items(created_by);")
    # 动态检查并添加 product_items 新增字段 (brand 字段等向下兼容)
    cursor.execute("PRAGMA table_info(product_items);")
    existing_items_cols = [col["name"] for col in cursor.fetchall()]
    if "brand" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN brand TEXT DEFAULT '';")
    if "product_identifier" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN product_identifier TEXT DEFAULT '';")
    if "title_translation" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN title_translation TEXT DEFAULT '';")
    if "identifier_translation" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN identifier_translation TEXT DEFAULT '';")
    if "category_name" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN category_name TEXT DEFAULT '';")
    if "category_type" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN category_type TEXT DEFAULT '';")

    if "category_node_path" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN category_node_path TEXT DEFAULT '';")
    if "category_attrs_json" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN category_attrs_json TEXT DEFAULT '{}';")
    if "amazon_link" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN amazon_link TEXT DEFAULT '';")
    if "source_link" not in existing_items_cols:
        cursor.execute("ALTER TABLE product_items ADD COLUMN source_link TEXT DEFAULT '';")

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_items_brand ON product_items(brand);")

    # 0.0.1 大模型调用日志表 (记录每次五点描述调用的请求与回复, 用于 token 统计)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS llm_call_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        scene TEXT DEFAULT 'bullets',
        source TEXT DEFAULT '',
        model TEXT DEFAULT '',
        title TEXT DEFAULT '',
        prompt TEXT DEFAULT '',
        response TEXT DEFAULT '',
        status TEXT DEFAULT 'success',
        error_detail TEXT DEFAULT '',
        prompt_tokens INTEGER DEFAULT 0,
        completion_tokens INTEGER DEFAULT 0,
        total_tokens INTEGER DEFAULT 0,
        duration_ms INTEGER DEFAULT 0,
        created_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_llm_logs_created_at ON llm_call_logs(created_at);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_llm_logs_scene ON llm_call_logs(scene);")
    # 旧库向下兼容: 补充缺失字段
    cursor.execute("PRAGMA table_info(llm_call_logs);")
    existing_llm_cols = [col["name"] for col in cursor.fetchall()]
    for col_def, col_name in [
        ("title TEXT DEFAULT ''", "title"),
        ("prompt_tokens INTEGER DEFAULT 0", "prompt_tokens"),
        ("completion_tokens INTEGER DEFAULT 0", "completion_tokens"),
        ("total_tokens INTEGER DEFAULT 0", "total_tokens"),
        ("duration_ms INTEGER DEFAULT 0", "duration_ms"),
        ("created_by TEXT DEFAULT ''", "created_by"),
    ]:
        if col_name not in existing_llm_cols:
            cursor.execute(f"ALTER TABLE llm_call_logs ADD COLUMN {col_def};")


    # 0.0.2 类目下拉选项日文→中文翻译缓存 (全站唯一标签只翻译一次)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS label_translations (
        source_text TEXT PRIMARY KEY,
        zh_text TEXT NOT NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 0.1 SKU 与 EAN 对应流水映射表 (每新增一个 SKU+EAN 自动新增一条)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS sku_ean_mappings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sku VARCHAR(64) NOT NULL UNIQUE,
        ean VARCHAR(32) NOT NULL,
        parent_sku VARCHAR(64) DEFAULT '',
        store_account VARCHAR(64) DEFAULT '',
        created_by VARCHAR(64) DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_mapping_ean ON sku_ean_mappings(ean);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_mapping_parent_sku ON sku_ean_mappings(parent_sku);")

    # 1. 自动化上件任务日志表
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS publish_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL,
        status TEXT NOT NULL,
        log_content TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (product_id) REFERENCES product_items (id) ON DELETE CASCADE
    );
    """)

    # 2. 系统全局配置表 (店铺列表、快递费与计价参数、本地归档存储目录等)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS system_settings (
        key TEXT PRIMARY KEY,
        value_json TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 初始化默认店铺账号配置 (支持店铺-品牌 1对1 必填映射)
    cursor.execute("SELECT value_json FROM system_settings WHERE key = 'store_accounts';")
    if not cursor.fetchone():
        default_stores = [
            {"store_name": "金梧汇辰", "brand_name": "JINWU"},
            {"store_name": "店小秘通用测试", "brand_name": "DXM"}
        ]
        cursor.execute("INSERT INTO system_settings (key, value_json) VALUES (?, ?);", 
                       ("store_accounts", json.dumps(default_stores, ensure_ascii=False)))

    # 初始化默认物流计价参数配置
    cursor.execute("SELECT value_json FROM system_settings WHERE key = 'pricing_config';")
    if not cursor.fetchone():
        default_pricing = {
            "tax_rate": 0.17,
            "exchange_rate": 23.0,
            "price_coefficient": 26.0,
            "default_profit_coeff": 1.0
        }
        cursor.execute("INSERT INTO system_settings (key, value_json) VALUES (?, ?);", 
                       ("pricing_config", json.dumps(default_pricing, ensure_ascii=False)))

    # 初始化默认本地图片与产品归档目录配置 (分 Mac 和 Windows)
    cursor.execute("SELECT value_json FROM system_settings WHERE key = 'storage_path_mac';")
    if not cursor.fetchone():
        cursor.execute("INSERT INTO system_settings (key, value_json) VALUES (?, ?);", 
                       ("storage_path_mac", json.dumps("/Users/gx/Desktop/products", ensure_ascii=False)))

    cursor.execute("SELECT value_json FROM system_settings WHERE key = 'storage_path_win';")
    if not cursor.fetchone():
        cursor.execute("INSERT INTO system_settings (key, value_json) VALUES (?, ?);", 
                       ("storage_path_win", json.dumps("D:\\products", ensure_ascii=False)))

    # 初始化默认相对路径 (main 文件夹与 sku 文件夹)
    cursor.execute("SELECT value_json FROM system_settings WHERE key = 'storage_rel_main';")
    if not cursor.fetchone():
        cursor.execute("INSERT INTO system_settings (key, value_json) VALUES (?, ?);", 
                       ("storage_rel_main", json.dumps("main", ensure_ascii=False)))

    cursor.execute("SELECT value_json FROM system_settings WHERE key = 'storage_rel_sku';")
    if not cursor.fetchone():
        cursor.execute("INSERT INTO system_settings (key, value_json) VALUES (?, ?);", 
                       ("storage_rel_sku", json.dumps("sku", ensure_ascii=False)))

    # 初始化内嵌「图片服务 / DB Agent」访问令牌 (异地桌面上件助手 X-DB-Token 校验)
    cursor.execute("SELECT value_json FROM system_settings WHERE key = 'db_agent_token';")
    if not cursor.fetchone():
        cursor.execute("INSERT INTO system_settings (key, value_json) VALUES (?, ?);",
                       ("db_agent_token", json.dumps(DB_AGENT_TOKEN or "erp2024", ensure_ascii=False)))

    # 初始化默认 Session 有效期 (小时，默认 1.0h)
    cursor.execute("SELECT value_json FROM system_settings WHERE key = 'session_expire_hours';")
    if not cursor.fetchone():
        cursor.execute("INSERT INTO system_settings (key, value_json) VALUES (?, ?);", 
                       ("session_expire_hours", json.dumps(1.0, ensure_ascii=False)))

    # 5. 用户表 (RBAC 角色鉴权: admin / user)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        salt TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'user',
        display_name TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'active',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 6. 用户登录 Session 表
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS user_sessions (
        token TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        expires_at TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
    );
    """)

    # 7. 任务管理表 (tasks)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT DEFAULT '',
        reference_url TEXT DEFAULT '',
        instructions TEXT DEFAULT '',
        assigned_by TEXT NOT NULL,
        assigned_to TEXT NOT NULL,
        assigned_to_name TEXT DEFAULT '',
        assigned_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        result_url TEXT DEFAULT '',
        submitted_at DATETIME,
        product_id INTEGER DEFAULT 0,
        product_title TEXT DEFAULT '',
        product_parent_sku TEXT DEFAULT '',
        product_main_image TEXT DEFAULT '',
        status TEXT DEFAULT 'pending',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 8. 广告投放任务表 (赛狐 SP 批量创建广告 - 任务参数落库)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ad_campaign_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_name TEXT NOT NULL DEFAULT '',
        shop_name TEXT NOT NULL DEFAULT '',
        create_mode TEXT NOT NULL DEFAULT '所有产品合并创建广告',
        start_date TEXT DEFAULT '',
        end_date TEXT DEFAULT '',
        daily_budget REAL NOT NULL DEFAULT 300,
        bid_strategy TEXT NOT NULL DEFAULT '动态竞价-只降低',
        default_bid REAL NOT NULL DEFAULT 30,
        asins_json TEXT NOT NULL DEFAULT '[]',
        asin_count INTEGER NOT NULL DEFAULT 0,
        batch_size INTEGER NOT NULL DEFAULT 10,
        auto_dedup INTEGER NOT NULL DEFAULT 1,
        trim_variants INTEGER NOT NULL DEFAULT 1,
        trim_keep INTEGER NOT NULL DEFAULT 5,
        status TEXT NOT NULL DEFAULT 'pending',
        last_run_id INTEGER DEFAULT 0,
        last_result TEXT DEFAULT '',
        last_run_at DATETIME,
        created_by TEXT DEFAULT '',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ad_tasks_status ON ad_campaign_tasks(status);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ad_tasks_shop ON ad_campaign_tasks(shop_name);")
    # 旧库向下兼容: 补充 auto_dedup 字段 (ASIN 自动去重开关, 默认关闭)
    cursor.execute("PRAGMA table_info(ad_campaign_tasks);")
    _ad_cols = [col["name"] for col in cursor.fetchall()]
    if "auto_dedup" not in _ad_cols:
        cursor.execute("ALTER TABLE ad_campaign_tasks ADD COLUMN auto_dedup INTEGER NOT NULL DEFAULT 1;")
    if "trim_variants" not in _ad_cols:
        cursor.execute("ALTER TABLE ad_campaign_tasks ADD COLUMN trim_variants INTEGER NOT NULL DEFAULT 1;")
    if "trim_keep" not in _ad_cols:
        cursor.execute("ALTER TABLE ad_campaign_tasks ADD COLUMN trim_keep INTEGER NOT NULL DEFAULT 5;")
    # 广告任务集: 统计结果按「每日预算+默认竞价」批量生成的任务归属同一个任务集
    if "set_id" not in _ad_cols:
        cursor.execute("ALTER TABLE ad_campaign_tasks ADD COLUMN set_id INTEGER NOT NULL DEFAULT 0;")

    # 8.1 广告任务集 (一个任务集 = 多套「每日预算+默认竞价」对应的多个广告任务)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ad_task_sets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        set_name TEXT NOT NULL DEFAULT '',
        shop_name TEXT DEFAULT '',
        start_date TEXT DEFAULT '',
        create_mode TEXT DEFAULT '',
        task_count INTEGER DEFAULT 0,
        asin_total INTEGER DEFAULT 0,
        source TEXT DEFAULT 'ads_analysis',
        created_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ad_tasks_set_id ON ad_campaign_tasks(set_id);")

    # 9. 广告任务执行记录表 (每次「自动投放」登记一条执行结果)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ad_task_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL,
        task_name TEXT DEFAULT '',
        status TEXT NOT NULL DEFAULT 'running',
        submitted INTEGER NOT NULL DEFAULT 0,
        batch_count INTEGER DEFAULT 0,
        total_asins INTEGER DEFAULT 0,
        entered_count INTEGER DEFAULT 0,
        skipped_count INTEGER DEFAULT 0,
        skip_detail_json TEXT DEFAULT '[]',
        verify_json TEXT DEFAULT '{}',
        result_msg TEXT DEFAULT '',
        log_text TEXT DEFAULT '',
        operator TEXT DEFAULT '',
        started_at DATETIME,
        finished_at DATETIME,
        duration_ms INTEGER DEFAULT 0
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ad_runs_task_id ON ad_task_runs(task_id);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ad_runs_started_at ON ad_task_runs(started_at);")

    # 9.1 ASIN 生成池 - 导入批次表 (赛狐导出的在线产品父子ASIN, 每次追加导入)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS asin_import_batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        imported_at TEXT NOT NULL,
        filename TEXT DEFAULT '',
        excel_rows INTEGER DEFAULT 0,
        pair_count INTEGER DEFAULT 0,
        parent_count INTEGER DEFAULT 0,
        imported_by TEXT DEFAULT ''
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_asin_batches_time ON asin_import_batches(imported_at);")

    # 9.2 ASIN 生成池 - 父子关系表 (按批次归属, 生成算法仅取最新批次)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS asin_parent_child (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id INTEGER NOT NULL,
        parent TEXT NOT NULL,
        child TEXT NOT NULL,
        UNIQUE(batch_id, parent, child)
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_asin_pc_batch ON asin_parent_child(batch_id);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_asin_pc_child ON asin_parent_child(child);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_asin_pc_parent ON asin_parent_child(parent);")

    # 9.3 ASIN 生成池 - 获取记录 (每次生成的输入/结果/忽略ASIN)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS asin_query_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        queried_at TEXT NOT NULL,
        batch_id INTEGER NOT NULL,
        input_count INTEGER DEFAULT 0,
        result_count INTEGER DEFAULT 0,
        input_asins_json TEXT DEFAULT '[]',
        result_asins_json TEXT DEFAULT '[]',
        ignored_asins_json TEXT DEFAULT '[]',
        created_by TEXT DEFAULT ''
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_asin_query_time ON asin_query_logs(queried_at);")

    # 10. 知识库与常用工具网站表 (三部分: 1.网站名称 2.网址5分段 3.说明)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS knowledge_sites (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        url_part1 TEXT DEFAULT '',
        url_part2 TEXT DEFAULT '',
        url_part3 TEXT DEFAULT '',
        url_part4 TEXT DEFAULT '',
        url_part5 TEXT DEFAULT '',
        description TEXT DEFAULT '',
        sort_order INTEGER DEFAULT 0,
        created_by VARCHAR(64) DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_sort ON knowledge_sites(sort_order, id);")

    # 10.0a knowledge_sites 增加"网址归属"列 (旧库自动迁移)
    cursor.execute("PRAGMA table_info(knowledge_sites);")
    _kb_cols = {r[1] for r in cursor.fetchall()}
    if "category" not in _kb_cols:
        cursor.execute("ALTER TABLE knowledge_sites ADD COLUMN category TEXT DEFAULT '';")
        print("📚 knowledge_sites 已迁移新增 category (网址归属) 列")

    # 10.0b 网址归属表 (归属名称唯一, 支持上传归属图标; list 页按归属分组排序)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS knowledge_categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE,
        icon_path TEXT DEFAULT '',
        sort_order INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    # 10.0c 预置 4 个归属与内置默认图标 (用户可后续自行上传图标覆盖)
    default_categories = [
        ("亚马逊", "/static/img/category/amazon.svg", 1),
        ("拼多多", "/static/img/category/pinduoduo.svg", 2),
        ("店小秘", "/static/img/category/dianxiaomi.svg", 3),
        ("1688", "/static/img/category/1688.svg", 4),
    ]
    for _name, _icon, _sort in default_categories:
        cursor.execute(
            "INSERT OR IGNORE INTO knowledge_categories (name, icon_path, sort_order) VALUES (?, ?, ?);",
            (_name, _icon, _sort)
        )

    # 10.1 初始化默认知识库常用网址 (若表为空则自动写入初始条目)
    cursor.execute("SELECT count(*) FROM knowledge_sites;")
    if cursor.fetchone()[0] == 0:
        default_sites = [
            ("亚马逊-以图搜图", "https://www.amazon.co.jp/stylesnap", "", "", "", "", "", 1, "admin"),
            ("亚马逊-用户端", "https://www.amazon.co.jp/", "", "", "", "", "", 2, "admin"),
            ("亚马逊-销量榜", "https://www.amazon.co.jp/gp/bestsellers", "", "", "", "", "", 3, "admin"),
            ("亚马逊-商标品牌端", "https://brandregistry.amazon.com.au", "", "", "", "", "", 4, "admin"),
            ("亚马逊-通过asin搜", "https://www.amazon.co.jp/dp/", "{var}", "?th=1", "", "", "", 5, "admin"),
            ("海关编码", "www.hsbianma.com", "", "", "", "", "查看相关抖音介绍：抖音：9.43 :6pm o@D.us kCU:/ 05/02 亚马逊FBM发货实操教程！ # 亚马逊 # 亚马逊运营 # 亚马逊FBM # 跨境电商 # 亚马逊新手开店  https://v.douyin.com/GaSt0cAABZM/ 复制此链接，打开Dou音搜索，直接观看视频！", 6, "admin"),
        ]
        cursor.executemany("""
        INSERT INTO knowledge_sites (
            title, url_part1, url_part2, url_part3, url_part4, url_part5,
            description, sort_order, created_by
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
        """, default_sites)
        print("📚 已初始化默认知识库常用网址 (6 条)")

    # 10.2 提示词模板表 (知识库子菜单: 管理员维护多套提示词模板, 所有用户可查阅复制)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS prompt_templates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        content TEXT NOT NULL DEFAULT '',
        description TEXT DEFAULT '',
        sort_order INTEGER DEFAULT 0,
        created_by VARCHAR(64) DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_prompt_sort ON prompt_templates(sort_order, id);")

    # 10.3 知识库文档表 (知识库子菜单: 上传各类文档, 所有用户可查阅下载, 管理员可上传/删除)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS knowledge_documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        filename TEXT NOT NULL,
        ext TEXT DEFAULT '',
        size INTEGER DEFAULT 0,
        description TEXT DEFAULT '',
        uploaded_by VARCHAR(64) DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_kbdoc_time ON knowledge_documents(created_at);")

    # 11. 货代管理表 (货代基本信息 + 在线链接, 链接点击后新页签打开)
    #     website=货代网址; reg_user/reg_password=货代系统注册凭据 (仅管理员可见)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS forwarders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        contact TEXT DEFAULT '',
        phone TEXT DEFAULT '',
        website TEXT DEFAULT '',
        reg_user TEXT DEFAULT '',
        reg_password TEXT DEFAULT '',
        shipping_address TEXT DEFAULT '',
        settlement_method TEXT DEFAULT '',
        remark TEXT DEFAULT '',
        links_json TEXT NOT NULL DEFAULT '[]',
        sort_order INTEGER DEFAULT 0,
        created_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_forwarders_sort ON forwarders(sort_order, id);")
    # 旧库向下兼容: 补充货代网址与注册凭据字段
    cursor.execute("PRAGMA table_info(forwarders);")
    _fwd_cols = [col["name"] for col in cursor.fetchall()]
    for _col_def, _col_name in [
        ("website TEXT DEFAULT ''", "website"),
        ("reg_user TEXT DEFAULT ''", "reg_user"),
        ("reg_password TEXT DEFAULT ''", "reg_password"),
        ("shipping_address TEXT DEFAULT ''", "shipping_address"),
        ("settlement_method TEXT DEFAULT ''", "settlement_method"),
    ]:
        if _col_name not in _fwd_cols:
            cursor.execute(f"ALTER TABLE forwarders ADD COLUMN {_col_def};")

    # 12. 货代在线登记文档定时采集 (无头浏览器直读腾讯文档 → 每日快照 → 7天未发货告警)
    #     快照: 每文档每 sheet 每日全量行, row_json 按列名存; sheet_name 字段区分 sheet
    #     幂等: 同一 (link_url, sheet_name, biz_date) 重跑先删后插
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS forwarder_doc_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        forwarder_id INTEGER DEFAULT 0,
        forwarder_name TEXT DEFAULT '',
        link_label TEXT DEFAULT '',
        link_url TEXT DEFAULT '',
        doc_id TEXT DEFAULT '',
        sheet_name TEXT DEFAULT '',
        sheet_id TEXT DEFAULT '',
        row_index INTEGER DEFAULT 0,
        row_json TEXT DEFAULT '{}',
        biz_date TEXT NOT NULL,
        collected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_fwd_snap_date ON forwarder_doc_snapshots(biz_date, link_url, sheet_name);
    """)
    # 7天未发货告警: 采购日期可解析 + 发货列为空 + 超期天数 >= 阈值 (阈值可配, 默认7, 大于等于)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS forwarder_ship_alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        forwarder_id INTEGER DEFAULT 0,
        forwarder_name TEXT DEFAULT '',
        link_label TEXT DEFAULT '',
        link_url TEXT DEFAULT '',
        sheet_name TEXT DEFAULT '',
        row_index INTEGER DEFAULT 0,
        purchase_date TEXT DEFAULT '',
        days_elapsed INTEGER DEFAULT 0,
        row_json TEXT DEFAULT '{}',
        biz_date TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_fwd_alert_date ON forwarder_ship_alerts(biz_date, forwarder_id);
    """)
    # 12b. 货代采集 Sheet 登记表 (每个 sheet 每次采集登记一行, 含空数据 sheet)
    #      用于采集结果页展示「这个货代有哪些 sheet」(即使当日无数据)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS forwarder_doc_sheets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        forwarder_id INTEGER DEFAULT 0,
        forwarder_name TEXT DEFAULT '',
        link_url TEXT DEFAULT '',
        doc_id TEXT DEFAULT '',
        sheet_name TEXT DEFAULT '',
        sheet_id TEXT DEFAULT '',
        row_count INTEGER DEFAULT 0,
        biz_date TEXT NOT NULL,
        collected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_fwd_sheets ON forwarder_doc_sheets(biz_date, forwarder_id);
    """)
    # 采集批次日志
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS forwarder_doc_sync_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        biz_date TEXT NOT NULL,
        trigger_type TEXT DEFAULT 'manual',
        status TEXT DEFAULT 'running',
        docs_total INTEGER DEFAULT 0,
        docs_ok INTEGER DEFAULT 0,
        docs_failed INTEGER DEFAULT 0,
        rows_total INTEGER DEFAULT 0,
        alert_rows INTEGER DEFAULT 0,
        email_status TEXT DEFAULT '',
        message TEXT DEFAULT '',
        duration_ms INTEGER DEFAULT 0,
        started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        finished_at TIMESTAMP
    );
    """)

    # 12bb. 每日订单同步执行日志 (页面「同步记录」数据源)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS order_sync_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trigger_type TEXT DEFAULT 'manual',
        days INTEGER DEFAULT 0,
        status TEXT DEFAULT '',
        started_at TEXT DEFAULT '',
        finished_at TEXT DEFAULT '',
        duration_s INTEGER DEFAULT 0,
        summary_json TEXT DEFAULT '',
        error TEXT DEFAULT ''
    );
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_order_sync_logs_started ON order_sync_logs(started_at);
    """)

    # 12bc. 邮件订单落库 (仅指定发件人, 结构化存储; 页面: 订单管理 → 邮件订单)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS mail_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source TEXT DEFAULT '',            -- imap / local
        uid TEXT DEFAULT '',               -- 来源内唯一 id
        mailbox TEXT DEFAULT '',
        sender_name TEXT DEFAULT '',
        sender_email TEXT DEFAULT '',
        subject TEXT DEFAULT '',
        received_at TEXT DEFAULT '',       -- YYYY-MM-DD HH:MM:SS
        order_sn TEXT DEFAULT '',
        sku TEXT DEFAULT '',
        product_title TEXT DEFAULT '',
        qty INTEGER DEFAULT 0,
        amount TEXT DEFAULT '',
        message_id TEXT DEFAULT '',
        body TEXT DEFAULT '',
        raw_json TEXT DEFAULT '',
        fetched_at TEXT DEFAULT '',
        UNIQUE(source, uid)
    );
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_mail_msg_received ON mail_messages(received_at);
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_mail_msg_sku ON mail_messages(sku);
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_mail_msg_order ON mail_messages(order_sn);
    """)
    # 邮件订单字段扩展 (老库补列): 商品状况/税费/积分/亚马逊所收费用/收益
    _mail_cols = {r[1] for r in cursor.execute("PRAGMA table_info(mail_messages)")}
    for _name, _ddl in (
        ("message_id", "TEXT DEFAULT ''"),
        ("item_condition", "TEXT DEFAULT ''"),
        ("tax", "TEXT DEFAULT ''"),
        ("points", "INTEGER DEFAULT 0"),
        ("amazon_fee", "TEXT DEFAULT ''"),
        ("net_profit", "TEXT DEFAULT ''"),
    ):
        if _name not in _mail_cols:
            cursor.execute(f"ALTER TABLE mail_messages ADD COLUMN {_name} {_ddl}")
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_mail_msg_mid ON mail_messages(message_id);
    """)

    # 12bb. 客户账单 (初岛国际物流结算清单): 按转单号码关联订单运单号
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS customer_bills (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        transfer_no TEXT NOT NULL UNIQUE,
        seq_no TEXT DEFAULT '', biz_date TEXT DEFAULT '', customer_no TEXT DEFAULT '',
        receiver TEXT DEFAULT '', address TEXT DEFAULT '', product_name TEXT DEFAULT '',
        pieces TEXT DEFAULT '', actual_weight TEXT DEFAULT '', size TEXT DEFAULT '',
        length TEXT DEFAULT '', width TEXT DEFAULT '', height TEXT DEFAULT '',
        girth TEXT DEFAULT '', volume_weight TEXT DEFAULT '', total_weight TEXT DEFAULT '',
        half_charge TEXT DEFAULT '', billing_weight TEXT DEFAULT '', freight TEXT DEFAULT '',
        remote_fee TEXT DEFAULT '', total_receivable TEXT DEFAULT '', remark TEXT DEFAULT '',
        sale_product TEXT DEFAULT '', batch TEXT DEFAULT '', customer_name TEXT DEFAULT '',
        settle_date TEXT DEFAULT '', filename TEXT DEFAULT '', raw_json TEXT DEFAULT '',
        imported_at TEXT DEFAULT ''
    );
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_customer_bills_transfer ON customer_bills(transfer_no);
    """)

    # 12c. 初道物流运单库 (运单管理: 运单查询/轨迹跟踪页面数据源)
    #      tracking_number=初道运单号(shipper_hawbcode, 查轨迹用); 参考号/尾程/渠道单号独立存储
    #      tracking_number 唯一索引 (NULL 可重复, 空值用 NULL 不用 '')
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS forwarder_waybills (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        reference_no TEXT,
        tracking_number TEXT,
        server_hawbcode TEXT DEFAULT '',
        channel_hawbcode TEXT DEFAULT '',
        dest_country TEXT DEFAULT '',
        track_status TEXT DEFAULT '',
        track_status_name TEXT DEFAULT '',
        last_track_desc TEXT DEFAULT '',
        last_track_time TEXT DEFAULT '',
        source TEXT DEFAULT 'paste',
        note TEXT DEFAULT '',
        created_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_waybill_track ON forwarder_waybills(tracking_number) WHERE tracking_number IS NOT NULL;")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_waybill_ref ON forwarder_waybills(reference_no);")
    # 时区修正 (一次性): 存量 created_at/updated_at 由 CURRENT_TIMESTAMP 写入实为 UTC, 整体 +8h 修正为北京时间;
    # 之后 waybill_service 写入改用本地时间, 以标记键保证本迁移只执行一次
    if not get_setting("waybill_tz_fixed_v1"):
        cursor.execute(
            "UPDATE forwarder_waybills SET "
            "created_at = datetime(created_at, '+8 hours'), "
            "updated_at = datetime(updated_at, '+8 hours')")
        # 标记键在 init_db 同一事务内写入 (set_setting 另开连接会与未提交事务撞写锁)
        cursor.execute("""
        INSERT INTO system_settings (key, value_json, updated_at)
        VALUES ('waybill_tz_fixed_v1', 'true', CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = CURRENT_TIMESTAMP;
        """)

    # 12d. 妙手订单包裹库 (订单管理页面数据源: 订单+收件人+商品明细+物流)
    #      package_id 为妙手包裹唯一id (opOrderPackageId), 同步按它幂等 UPSERT
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS miaoshou_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        package_id TEXT NOT NULL UNIQUE,
        order_sn TEXT DEFAULT '',
        app_package_no TEXT DEFAULT '',
        platform TEXT DEFAULT '',
        platform_name TEXT DEFAULT '',
        site TEXT DEFAULT '',
        shop_id TEXT DEFAULT '',
        shop_name TEXT DEFAULT '',
        order_status TEXT DEFAULT '',
        order_status_text TEXT DEFAULT '',
        platform_status TEXT DEFAULT '',
        package_status TEXT DEFAULT '',
        package_status_text TEXT DEFAULT '',
        currency TEXT DEFAULT '',
        order_amount REAL DEFAULT 0,
        pay_amount REAL DEFAULT 0,
        product_amount REAL DEFAULT 0,
        commission_fee REAL DEFAULT 0,
        gmt_order TEXT DEFAULT '',
        gmt_pay TEXT DEFAULT '',
        gmt_delivery TEXT DEFAULT '',
        gmt_last_delivery TEXT DEFAULT '',
        dest_country TEXT DEFAULT '',
        dest_country_name TEXT DEFAULT '',
        receiver_state TEXT DEFAULT '',
        tracking_no TEXT DEFAULT '',
        prev_tracking_no TEXT DEFAULT '',
        tracking_no_manual INTEGER DEFAULT 0,
        tracking_company TEXT DEFAULT '',
        purchase_date TEXT DEFAULT '',
        domestic_package_count INTEGER DEFAULT 0,
        domestic_tracking_no TEXT DEFAULT '',
        track_status_name TEXT DEFAULT '',
        track_desc TEXT DEFAULT '',
        track_time TEXT DEFAULT '',
        track_refreshed_at TEXT DEFAULT '',
        items_count INTEGER DEFAULT 0,
        items_json TEXT DEFAULT '[]',
        raw_json TEXT DEFAULT '{}',
        product_label TEXT DEFAULT '',
        product_label_short TEXT DEFAULT '',
        label_attempts INTEGER DEFAULT 0,
        sync_time TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    );
    """)
    # 旧库向下兼容: 商品标识 (WorkBuddy 大模型按商品标题识别"这是什么商品") 与识别尝试次数
    cursor.execute("PRAGMA table_info(miaoshou_orders);")
    existing_order_cols = [col["name"] for col in cursor.fetchall()]
    for col_def, col_name in [
        ("product_label TEXT DEFAULT ''", "product_label"),
        ("product_label_short TEXT DEFAULT ''", "product_label_short"),
        ("label_attempts INTEGER DEFAULT 0", "label_attempts"),
        # 运单轨迹快照 (与运单管理同源: 初道 gettrack)
        ("track_status_name TEXT DEFAULT ''", "track_status_name"),
        ("track_desc TEXT DEFAULT ''", "track_desc"),
        ("track_time TEXT DEFAULT ''", "track_time"),
        ("track_refreshed_at TEXT DEFAULT ''", "track_refreshed_at"),
        # 上一次运单号 (人工修正时保留一份, 用于对比展示)
        ("prev_tracking_no TEXT DEFAULT ''", "prev_tracking_no"),
        # 人工修改标记: 1 表示运单号被手工改过, 妙手同步不再覆盖该值
        ("tracking_no_manual INTEGER DEFAULT 0", "tracking_no_manual"),
        # 人工标记送达: 1 表示运单状态被手工标为「标记送达」, 轨迹同步不再覆盖
        ("track_status_manual INTEGER DEFAULT 0", "track_status_manual"),
        # 补录信息: 采购日期 / 国内包裹数量 / 国内单号 (人工录入, 同步不覆盖)
        ("purchase_date TEXT DEFAULT ''", "purchase_date"),
        ("domestic_package_count INTEGER DEFAULT 0", "domestic_package_count"),
        ("domestic_tracking_no TEXT DEFAULT ''", "domestic_tracking_no"),
        # 采购价 (可选): 列表内联编辑与补录弹窗共用同一字段
        ("purchase_price TEXT DEFAULT ''", "purchase_price"),
        # 配送城市 (店小秘 dxmPackageAddr.city 同步)
        ("receiver_city TEXT DEFAULT ''", "receiver_city"),
        # 采购链接 (可选): 补录录入, 详情展示可点击复制
        ("purchase_link TEXT DEFAULT ''", "purchase_link"),

    ]:
        if col_name not in existing_order_cols:
            cursor.execute(f"ALTER TABLE miaoshou_orders ADD COLUMN {col_def};")
    # 清理早期误加的「商标」字段 (品牌识别已改为商品品类识别)
    for legacy_col in ("brand_name", "brand_attempts"):
        if legacy_col in existing_order_cols:
            try:
                cursor.execute(f"ALTER TABLE miaoshou_orders DROP COLUMN {legacy_col};")
            except Exception:
                pass  # SQLite < 3.35 不支持 DROP COLUMN, 保留不影响功能
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_order_sn ON miaoshou_orders(order_sn);")

    # 12e. 订单单据附件 (采购单/采购发票/发货单/签收单/物流发票/清关证明, 每单每类可多份)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS order_docs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL,
        doc_type TEXT NOT NULL,
        file_name TEXT DEFAULT '',
        stored_name TEXT DEFAULT '',
        relative_url TEXT DEFAULT '',
        thumb_name TEXT DEFAULT '',
        mime_type TEXT DEFAULT '',
        size_bytes INTEGER DEFAULT 0,
        uploaded_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_order_docs_order ON order_docs(order_id, doc_type);")
    # 旧库向下兼容: 文档首页快照文件名 (用于列表/弹窗预览)
    cursor.execute("PRAGMA table_info(order_docs);")
    existing_doc_cols = [col["name"] for col in cursor.fetchall()]
    if "thumb_name" not in existing_doc_cols:
        cursor.execute("ALTER TABLE order_docs ADD COLUMN thumb_name TEXT DEFAULT '';")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_order_gmt ON miaoshou_orders(gmt_order);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_order_status ON miaoshou_orders(package_status);")

    # 13.1 英文标识逐词翻译词表 (商品标识悬停提示用, 可人工扩充)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS word_glossary (
        word TEXT PRIMARY KEY,
        zh TEXT DEFAULT '',
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 13. 店小秘订单剩余发货时间采集 (临期预警: 黄=剩余<warn_hours / 红=剩余<danger_hours / 超时=剩余<=0)
    #     快照幂等: 每轮 UPSERT (按 order_no); 消失/已发货订单保留最近快照 (last_seen_at 判定)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS dxm_order_deadlines (
        order_no TEXT PRIMARY KEY,
        shop_name TEXT DEFAULT '',
        site TEXT DEFAULT '',
        order_status TEXT DEFAULT '',
        deadline_at TEXT DEFAULT '',
        latest_delivery_at TEXT DEFAULT '',
        remaining_minutes INTEGER DEFAULT -1,
        alert_level INTEGER DEFAULT 0,
        alerted_levels TEXT DEFAULT '',
        first_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_dxm_order_remain ON dxm_order_deadlines(remaining_minutes);")
    # 旧库迁移: 亚马逊最迟送达日期 (店小秘 latestDeliveryDateStr, 北京时间)
    cursor.execute("PRAGMA table_info(dxm_order_deadlines);")
    _dxm_dl_cols = {r[1] for r in cursor.fetchall()}
    if "latest_delivery_at" not in _dxm_dl_cols:
        cursor.execute("ALTER TABLE dxm_order_deadlines ADD COLUMN latest_delivery_at TEXT DEFAULT '';")
    # 采集批次日志 (含登录状态, 供状态页展示最近采集时间/登录状态)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS dxm_order_sync_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trigger_type TEXT DEFAULT 'manual',
        status TEXT DEFAULT 'running',
        login_status TEXT DEFAULT '',
        orders_total INTEGER DEFAULT 0,
        alert_yellow INTEGER DEFAULT 0,
        alert_red INTEGER DEFAULT 0,
        alert_expired INTEGER DEFAULT 0,
        email_status TEXT DEFAULT '',
        message TEXT DEFAULT '',
        duration_ms INTEGER DEFAULT 0,
        started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        finished_at TIMESTAMP
    );
    """)

    # 日本法定节假日日历 (date.nager.at 定时同步, 供月历展示与大节日邮件提醒)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS jp_holidays (
        date TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        local_name TEXT DEFAULT '',
        types TEXT DEFAULT '',
        synced_at TEXT DEFAULT ''
    );
    """)

    # ═══════════ 广告分析: 在线产品 / 广告活动 / 广告组 (原始列存 data JSON) ═══════════
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ads_products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        asin TEXT NOT NULL UNIQUE,
        parent_asin TEXT DEFAULT '',
        msku TEXT DEFAULT '',
        sku TEXT DEFAULT '',
        parent_sku TEXT DEFAULT '',
        price REAL DEFAULT 0,
        status TEXT DEFAULT '',
        title TEXT DEFAULT '',
        image TEXT DEFAULT '',
        auto_ad INTEGER DEFAULT 0,
        data TEXT DEFAULT '{}',
        import_time TEXT DEFAULT ''
    );
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ads_campaigns (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT DEFAULT '',
        name TEXT NOT NULL,
        shop TEXT DEFAULT '',
        state TEXT DEFAULT '',
        service_state TEXT DEFAULT '',
        bid_strategy TEXT DEFAULT '',
        daily_budget TEXT DEFAULT '',
        ad_type TEXT DEFAULT '',
        targeting TEXT DEFAULT '',
        product_asin TEXT DEFAULT '',
        parent_asin TEXT DEFAULT '',
        data TEXT DEFAULT '{}',
        import_time TEXT DEFAULT '',
        UNIQUE(date, name)
    );
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ads_groups (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT DEFAULT '',
        name TEXT NOT NULL,
        campaign_name TEXT DEFAULT '',
        shop TEXT DEFAULT '',
        state TEXT DEFAULT '',
        service_state TEXT DEFAULT '',
        targeting TEXT DEFAULT '',
        default_bid TEXT DEFAULT '',
        products_count TEXT DEFAULT '',
        product_asin TEXT DEFAULT '',
        parent_asin TEXT DEFAULT '',
        data TEXT DEFAULT '{}',
        import_time TEXT DEFAULT '',
        UNIQUE(date, name, campaign_name)
    );
    """)
    # 广告研判: 人工录入的"新值"(每日预算/默认竞价) 与标记状态, 按广告组名持久化
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ads_group_marks (
        group_name TEXT PRIMARY KEY,
        new_budget TEXT DEFAULT '',
        new_bid TEXT DEFAULT '',
        marked INTEGER DEFAULT 0,
        update_time TEXT DEFAULT ''
    );
    """)

    # ═══════════ 履约中心 (独立模块: 订单跟踪/包裹/国内采购/发票/清关报税) ═══════════
    # 说明: 与现有 miaoshou_orders / order_docs 完全隔离; 仅从妙手缓存只读导入,
    #       现有订单管理页面的数据与接口不受影响。
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        platform TEXT DEFAULT '',
        shop_id TEXT DEFAULT '',
        shop_name TEXT DEFAULT '',
        order_sn TEXT NOT NULL,
        currency TEXT DEFAULT '',
        order_amount REAL DEFAULT 0,
        pay_amount REAL DEFAULT 0,
        order_status TEXT DEFAULT '',
        order_status_text TEXT DEFAULT '',
        gmt_order TEXT DEFAULT '',
        gmt_pay TEXT DEFAULT '',
        dest_country TEXT DEFAULT '',
        dest_country_name TEXT DEFAULT '',
        receiver_state TEXT DEFAULT '',
        items_count INTEGER DEFAULT 0,
        items_json TEXT DEFAULT '[]',
        source_row_id INTEGER DEFAULT 0,
        sync_time TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(platform, shop_id, order_sn)
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_orders_sn ON fm_orders(order_sn);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_orders_gmt ON fm_orders(gmt_order);")
    # 履约补录信息 (采购日期 / 国内包裹数量 / 国内单号): 履约模块独立保存, 不写回 orders 表
    cursor.execute("PRAGMA table_info(fm_orders);")
    _fm_order_cols = {r[1] for r in cursor.fetchall()}
    for _col_def, _col_name in [
        ("purchase_date TEXT DEFAULT ''", "purchase_date"),
        ("domestic_package_count INTEGER DEFAULT 0", "domestic_package_count"),
        ("domestic_tracking_no TEXT DEFAULT ''", "domestic_tracking_no"),
        # 采购价 (可选): 工作台列表内联编辑与补录弹窗共用同一字段
        ("purchase_price TEXT DEFAULT ''", "purchase_price"),
        # 采购链接 (可选): 补录录入, 详情展示可点击复制
        ("purchase_link TEXT DEFAULT ''", "purchase_link"),
        # 商品重量 (g, 补录录入) 与自动计算的报关金额 (USD, 3 USD/kg)
        ("product_weight_g TEXT DEFAULT ''", "product_weight_g"),
        ("customs_amount_usd TEXT DEFAULT ''", "customs_amount_usd"),
        # 配送城市 (店小秘 dxmPackageAddr.city 同步)
        ("receiver_city TEXT DEFAULT ''", "receiver_city"),
        # 原始报文 (收货人/备注等), 复制整行时使用, 保证履约模块自持数据
        ("raw_json TEXT DEFAULT '{}'", "raw_json"),
        # 在线发货文档登记情况: -1 未判定 / 1 已登记 / 0 未在线登记 / 2 在线缺信息 (仅运单未上网的订单会判定)
        ("online_registered INTEGER DEFAULT -1", "online_registered"),
        ("online_registered_at TEXT DEFAULT ''", "online_registered_at"),
        # 人工忽略「未在线登记」提醒: 1 表示已确认取消该订单的提醒
        ("online_unreg_ignored INTEGER DEFAULT 0", "online_unreg_ignored"),
        # 订单层级的邮件/账单费用 (邮件同步与账单导入时写入, list 展示)
        ("mail_tax TEXT DEFAULT ''", "mail_tax"),
        ("mail_points INTEGER DEFAULT 0", "mail_points"),
        ("mail_commission TEXT DEFAULT ''", "mail_commission"),
        ("mail_profit TEXT DEFAULT ''", "mail_profit"),
        ("bill_freight TEXT DEFAULT ''", "bill_freight"),
        # 其他扣费: 核算时从利润中扣除 (列表可编辑)
        ("other_fee TEXT DEFAULT ''", "other_fee"),
        # 订单备注: 列表内联编辑, 核算明细/导出展示
        ("remark TEXT DEFAULT ''", "remark"),
        # 国内物流轨迹 (百度搜索无头同步): 最新节点 / 路径 JSON / 同步时间
        ("domestic_track_desc TEXT DEFAULT ''", "domestic_track_desc"),
        ("domestic_track_time TEXT DEFAULT ''", "domestic_track_time"),
        ("domestic_track_details TEXT DEFAULT '[]'", "domestic_track_details"),
        ("domestic_track_refreshed_at TEXT DEFAULT ''", "domestic_track_refreshed_at"),
    ]:
        if _col_name not in _fm_order_cols:
            cursor.execute(f"ALTER TABLE fm_orders ADD COLUMN {_col_def};")
            print(f"📦 fm_orders 已迁移新增 {_col_name} 列")
    # 历史补录信息回填 (订单管理已录入的采购日期/国内信息, 仅填充空值, 不覆盖履约侧新数据)
    try:
        cursor.execute("""
            UPDATE fm_orders SET
                purchase_date = CASE WHEN purchase_date <> '' THEN purchase_date
                    ELSE COALESCE((SELECT m.purchase_date FROM miaoshou_orders m
                                   WHERE m.id = fm_orders.source_row_id), '') END,
                domestic_package_count = CASE WHEN domestic_package_count > 0 THEN domestic_package_count
                    ELSE COALESCE((SELECT m.domestic_package_count FROM miaoshou_orders m
                                   WHERE m.id = fm_orders.source_row_id), 0) END,
                domestic_tracking_no = CASE WHEN domestic_tracking_no <> '' THEN domestic_tracking_no
                    ELSE COALESCE((SELECT m.domestic_tracking_no FROM miaoshou_orders m
                                   WHERE m.id = fm_orders.source_row_id), '') END
            WHERE source_row_id > 0
        """)
    except Exception as _e:
        print(f"⚠️ 履约补录信息回填跳过: {_e}")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_packages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_package_id TEXT NOT NULL UNIQUE,
        app_package_no TEXT DEFAULT '',
        order_sn TEXT DEFAULT '',
        package_status TEXT DEFAULT '',
        package_status_text TEXT DEFAULT '',
        tracking_no TEXT DEFAULT '',
        tracking_company TEXT DEFAULT '',
        gmt_delivery TEXT DEFAULT '',
        gmt_last_delivery TEXT DEFAULT '',
        dest_country TEXT DEFAULT '',
        track_status_name TEXT DEFAULT '',
        track_desc TEXT DEFAULT '',
        track_time TEXT DEFAULT '',
        items_count INTEGER DEFAULT 0,
        items_json TEXT DEFAULT '[]',
        source_row_id INTEGER DEFAULT 0,
        sync_time TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_pkg_tracking ON fm_packages(tracking_no);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_pkg_appno ON fm_packages(app_package_no);")

    # 订单 ↔ 包裹: 多对多 (自动匹配 + 人工确认统一走此表)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_order_packages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL,
        package_id INTEGER NOT NULL,
        link_source TEXT DEFAULT 'miaoshou',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(order_id, package_id)
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_op_order ON fm_order_packages(order_id);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_op_pkg ON fm_order_packages(package_id);")

    # 国内采购单 (支持截图/转账凭证附件, 金额与明细结构化)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_purchase_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        purchase_no TEXT DEFAULT '',
        supplier_name TEXT DEFAULT '',
        purchase_date TEXT DEFAULT '',
        currency TEXT DEFAULT '',
        total_amount REAL DEFAULT 0,
        status TEXT DEFAULT '待付款',
        payment_status TEXT DEFAULT '未付款',
        source TEXT DEFAULT 'manual',
        parse_status TEXT DEFAULT '',
        parse_error TEXT DEFAULT '',
        raw_json TEXT DEFAULT '',
        note TEXT DEFAULT '',
        created_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_po_no ON fm_purchase_orders(purchase_no);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_po_date ON fm_purchase_orders(purchase_date);")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_purchase_order_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        purchase_order_id INTEGER NOT NULL,
        name TEXT DEFAULT '',
        spec TEXT DEFAULT '',
        unit TEXT DEFAULT '',
        quantity REAL DEFAULT 0,
        unit_price REAL DEFAULT 0,
        amount REAL DEFAULT 0,
        sort_order INTEGER DEFAULT 0
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_po_item ON fm_purchase_order_items(purchase_order_id);")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_purchase_order_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        purchase_order_id INTEGER NOT NULL,
        order_id INTEGER NOT NULL,
        allocated_amount REAL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(purchase_order_id, order_id)
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_poo_order ON fm_purchase_order_orders(order_id);")

    # 转账凭证解析后的结构化付款记录
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_purchase_payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        purchase_order_id INTEGER NOT NULL,
        document_id INTEGER DEFAULT 0,
        transaction_no TEXT DEFAULT '',
        paid_at TEXT DEFAULT '',
        amount REAL DEFAULT 0,
        currency TEXT DEFAULT '',
        payer TEXT DEFAULT '',
        payee TEXT DEFAULT '',
        method TEXT DEFAULT '',
        note TEXT DEFAULT '',
        parse_status TEXT DEFAULT '',
        parse_error TEXT DEFAULT '',
        raw_json TEXT DEFAULT '',
        created_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_pay_po ON fm_purchase_payments(purchase_order_id);")

    # 清关报税 (独立管理, 可挂订单也可独立存在)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_tax_certs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER DEFAULT 0,
        title TEXT DEFAULT '',
        cert_no TEXT DEFAULT '',
        cert_type TEXT DEFAULT '',
        tax_period TEXT DEFAULT '',
        country TEXT DEFAULT '',
        amount REAL DEFAULT 0,
        currency TEXT DEFAULT '',
        issued_date TEXT DEFAULT '',
        note TEXT DEFAULT '',
        status TEXT DEFAULT '已归档',
        created_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_tax_order ON fm_tax_certs(order_id);")

    # 统一附件: 采购单截图/转账凭证/发货单/签收单/清关报税/发票文件
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_type TEXT NOT NULL,
        owner_id INTEGER NOT NULL,
        category TEXT NOT NULL,
        file_name TEXT DEFAULT '',
        stored_name TEXT DEFAULT '',
        relative_url TEXT DEFAULT '',
        thumb_name TEXT DEFAULT '',
        mime_type TEXT DEFAULT '',
        size_bytes INTEGER DEFAULT 0,
        sha256 TEXT DEFAULT '',
        note TEXT DEFAULT '',
        uploaded_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_doc_owner ON fm_documents(owner_type, owner_id, category);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_doc_sha ON fm_documents(sha256);")

    # 发票 (订单/包裹/采购单均可关联, 也允许未关联)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_invoices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_kind TEXT DEFAULT '其他发票',
        invoice_code TEXT DEFAULT '',
        invoice_number TEXT DEFAULT '',
        invoice_date TEXT DEFAULT '',
        seller_name TEXT DEFAULT '',
        seller_tax_id TEXT DEFAULT '',
        buyer_name TEXT DEFAULT '',
        buyer_tax_id TEXT DEFAULT '',
        currency TEXT DEFAULT '',
        amount_excl_tax REAL DEFAULT 0,
        tax_amount REAL DEFAULT 0,
        total_amount REAL DEFAULT 0,
        total_in_words TEXT DEFAULT '',
        remark TEXT DEFAULT '',
        parse_status TEXT DEFAULT 'pending',
        parse_error TEXT DEFAULT '',
        verified INTEGER DEFAULT 0,
        raw_json TEXT DEFAULT '',
        model TEXT DEFAULT '',
        created_by TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_inv_no ON fm_invoices(invoice_number);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_inv_status ON fm_invoices(parse_status);")

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_invoice_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_id INTEGER NOT NULL,
        name TEXT DEFAULT '',
        spec TEXT DEFAULT '',
        unit TEXT DEFAULT '',
        quantity REAL DEFAULT 0,
        unit_price REAL DEFAULT 0,
        amount REAL DEFAULT 0,
        tax_rate TEXT DEFAULT '',
        sort_order INTEGER DEFAULT 0
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_inv_item ON fm_invoice_items(invoice_id);")

    # 店小秘缺运单号回填检查缓存 (避免每次同步重复查询同一批查不到的订单)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS dxm_tracking_check_cache (
        order_sn TEXT PRIMARY KEY,
        checked_at TEXT DEFAULT ''
    );
    """)

    # 履约订单「保存并提交DXM」执行步骤记录 (每单一条, 失败后从首个未成功步骤继续)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_dxm_submit_runs (
        order_id INTEGER PRIMARY KEY,
        order_sn TEXT DEFAULT '',
        status TEXT DEFAULT '',
        failed_step INTEGER DEFAULT 0,
        steps_json TEXT DEFAULT '{}',
        error_message TEXT DEFAULT '',
        started_at TEXT DEFAULT '',
        updated_at TEXT DEFAULT ''
    );
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS fm_invoice_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        invoice_id INTEGER NOT NULL,
        owner_type TEXT NOT NULL,
        owner_id INTEGER NOT NULL,
        allocated_amount REAL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(invoice_id, owner_type, owner_id)
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_fm_inv_link_owner ON fm_invoice_links(owner_type, owner_id);")

    # ═══════════ RBAC 权限体系: 菜单/角色/用户角色/角色权限点 ═══════════
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS roles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        description TEXT DEFAULT '',
        is_builtin INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS user_roles (
        user_id INTEGER NOT NULL,
        role_id INTEGER NOT NULL,
        UNIQUE(user_id, role_id)
    );
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS role_menus (
        role_id INTEGER NOT NULL,
        menu_key TEXT NOT NULL,
        UNIQUE(role_id, menu_key)
    );
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS role_permissions (
        role_id INTEGER NOT NULL,
        perm_key TEXT NOT NULL,
        UNIQUE(role_id, perm_key)
    );
    """)

    # 每日自动发货任务: 执行汇总 + 每单发货日志
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS auto_ship_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trigger_type TEXT DEFAULT 'scheduled',
        hours REAL DEFAULT 5,
        started_at TEXT DEFAULT '',
        finished_at TEXT DEFAULT '',
        duration_s INTEGER DEFAULT 0,
        total INTEGER DEFAULT 0,
        success INTEGER DEFAULT 0,
        failed INTEGER DEFAULT 0,
        status TEXT DEFAULT '',
        message TEXT DEFAULT ''
    );
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS auto_ship_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER DEFAULT 0,
        trigger_type TEXT DEFAULT 'scheduled',
        order_id INTEGER DEFAULT 0,
        order_sn TEXT DEFAULT '',
        deadline_at TEXT DEFAULT '',
        remaining_minutes INTEGER DEFAULT 0,
        status TEXT DEFAULT '',
        message TEXT DEFAULT '',
        tracking_no TEXT DEFAULT '',
        shipped_at TEXT DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_auto_ship_logs_run ON auto_ship_logs(run_id);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_auto_ship_logs_sn ON auto_ship_logs(order_sn);")

    # 预置角色 (admin=超管全量; user=普通用户 6 菜单+常用按钮权限)
    from server.services.rbac_service import BUILTIN_ROLES
    for role in BUILTIN_ROLES:
        cursor.execute("SELECT id FROM roles WHERE code = ?;", (role["code"],))
        row = cursor.fetchone()
        if not row:
            cursor.execute(
                "INSERT INTO roles (code, name, description, is_builtin) VALUES (?, ?, ?, 1);",
                (role["code"], role["name"], role["description"]))
            role_id = cursor.lastrowid
        else:
            role_id = row["id"]
        for mk in role["menus"]:
            cursor.execute("INSERT OR IGNORE INTO role_menus (role_id, menu_key) VALUES (?, ?);", (role_id, mk))
        for pk in role["permissions"]:
            cursor.execute("INSERT OR IGNORE INTO role_permissions (role_id, perm_key) VALUES (?, ?);", (role_id, pk))

    # 存量用户迁移: 无任何角色的用户按旧 role 字段绑定预置角色 (仅首次执行一次)
    cursor.execute("""
    INSERT OR IGNORE INTO user_roles (user_id, role_id)
    SELECT u.id, r.id FROM users u
    JOIN roles r ON r.code = CASE WHEN u.role = 'admin' THEN 'admin' ELSE 'user' END
    WHERE NOT EXISTS (SELECT 1 FROM user_roles ur WHERE ur.user_id = u.id);
    """)

    # 初始化默认管理员用户 (admin / admin)
    cursor.execute("SELECT id FROM users WHERE username = 'admin';")
    if not cursor.fetchone():
        import hashlib
        import secrets
        salt = secrets.token_hex(16)
        # PBKDF2-HMAC-SHA256 哈希
        pwd_hash = hashlib.pbkdf2_hmac('sha256', 'admin'.encode('utf-8'), salt.encode('utf-8'), 100000).hex()
        cursor.execute("""
        INSERT INTO users (username, password_hash, salt, role, display_name, status)
        VALUES (?, ?, ?, 'admin', '超级管理员', 'active');
        """, ('admin', pwd_hash, salt))
        print("👤 已初始化默认管理员账号: admin / admin (角色: admin)")

    conn.commit()
    conn.close()
    print("✅ 数据库表结构初始化/升级成功！")


def get_setting(key: str, default: Any = None) -> Any:
    """从数据库读取指定配置项"""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT value_json FROM system_settings WHERE key = ?;", (key,))
    row = cursor.fetchone()
    conn.close()
    if row and row["value_json"]:
        try:
            return json.loads(row["value_json"])
        except Exception:
            return default
    return default


def set_setting(key: str, value: Any) -> None:
    """保存或更新配置项"""
    conn = get_db_connection()
    cursor = conn.cursor()
    val_json = json.dumps(value, ensure_ascii=False)
    cursor.execute("""
    INSERT INTO system_settings (key, value_json, updated_at)
    VALUES (?, ?, CURRENT_TIMESTAMP)
    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = CURRENT_TIMESTAMP;
    """, (key, val_json))
    conn.commit()
    conn.close()


def delete_setting(key: str) -> None:
    """删除指定配置项 (不存在时静默跳过)"""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM system_settings WHERE key = ?;", (key,))
    conn.commit()
    conn.close()


def get_settings_by_prefix(prefix: str) -> dict:
    """按前缀批量读取配置项, 返回 {key_without_prefix: value}"""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT key, value_json FROM system_settings WHERE key LIKE ?;", (prefix.replace("%", r"\%") + "_%",))
    result = {}
    for row in cursor.fetchall():
        try:
            result[row["key"][len(prefix):]] = json.loads(row["value_json"])
        except Exception:
            continue
    conn.close()
    return result


if __name__ == "__main__":
    init_db()
