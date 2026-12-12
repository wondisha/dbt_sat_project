-- =============================================================================
-- 02_raw_feed.sql  —  simulated upstream feed + raw landing layer.
--
--   GENERATE_FEED(n)  : pretends to be the source system. Writes a batch of new
--                       orders, line items and customer updates as Parquet files
--                       into the internal stage @RAW.LANDING.
--   LOAD_RAW()        : the ingestion step. COPY INTO loads only files it has
--                       not loaded before (Snowflake tracks load history).
--
-- Run as DBT_ROLE after 01_infra.sql.
-- =============================================================================
USE ROLE DBT_ROLE;
USE WAREHOUSE DBT_WH;
CREATE SCHEMA IF NOT EXISTS ANALYTICS.RAW;
USE SCHEMA ANALYTICS.RAW;

CREATE STAGE IF NOT EXISTS LANDING
  FILE_FORMAT = (TYPE = PARQUET)
  COMMENT = 'Simulated drop zone: orders/, lineitems/, customer_updates/';

-- New order keys start well above the TPC-H range (max 6,000,000).
CREATE SEQUENCE IF NOT EXISTS ORDER_KEY_SEQ START = 10000001 INCREMENT = 1;

-- ---------- Raw tables (same column names as TPC-H, plus load metadata) ----------
CREATE TABLE IF NOT EXISTS ORDERS (
    O_ORDERKEY      NUMBER,
    O_CUSTKEY       NUMBER,
    O_ORDERSTATUS   VARCHAR(1),
    O_TOTALPRICE    NUMBER(12, 2),
    O_ORDERDATE     DATE,
    O_ORDERPRIORITY VARCHAR,
    O_CLERK         VARCHAR,
    O_SHIPPRIORITY  NUMBER,
    _FILE_NAME      VARCHAR,
    _LOADED_AT      TIMESTAMP_NTZ
);

CREATE TABLE IF NOT EXISTS LINEITEMS (
    L_ORDERKEY      NUMBER,
    L_PARTKEY       NUMBER,
    L_SUPPKEY       NUMBER,
    L_LINENUMBER    NUMBER,
    L_QUANTITY      NUMBER(12, 2),
    L_EXTENDEDPRICE NUMBER(12, 2),
    L_DISCOUNT      NUMBER(12, 2),
    L_TAX           NUMBER(12, 2),
    L_RETURNFLAG    VARCHAR(1),
    L_LINESTATUS    VARCHAR(1),
    L_SHIPDATE      DATE,
    L_COMMITDATE    DATE,
    L_RECEIPTDATE   DATE,
    L_SHIPINSTRUCT  VARCHAR,
    L_SHIPMODE      VARCHAR,
    _FILE_NAME      VARCHAR,
    _LOADED_AT      TIMESTAMP_NTZ
);

CREATE TABLE IF NOT EXISTS CUSTOMER_UPDATES (
    C_CUSTKEY       NUMBER,
    C_ACCTBAL       NUMBER(12, 2),
    C_MKTSEGMENT    VARCHAR,
    UPDATED_AT      TIMESTAMP_NTZ,
    _FILE_NAME      VARCHAR,
    _LOADED_AT      TIMESTAMP_NTZ
);

-- ---------- Simulated source system ----------
CREATE OR REPLACE PROCEDURE GENERATE_FEED(N_ORDERS NUMBER)
RETURNS STRING
LANGUAGE SQL
EXECUTE AS CALLER
AS
$$
DECLARE
    batch     STRING DEFAULT TO_VARCHAR(SYSDATE(), 'YYYYMMDD_HH24MISS');
    n_lines   NUMBER DEFAULT 0;
    n_updates NUMBER DEFAULT 0;
    stmt      STRING;
BEGIN
    -- 1. Order headers (1-7 lines each)
    CREATE OR REPLACE TEMPORARY TABLE _GEN_ORDERS AS
    SELECT
        ANALYTICS.RAW.ORDER_KEY_SEQ.NEXTVAL                       AS O_ORDERKEY,
        UNIFORM(1, 150000, RANDOM())                              AS O_CUSTKEY,
        CURRENT_DATE()                                            AS O_ORDERDATE,
        ARRAY_CONSTRUCT('1-URGENT', '2-HIGH', '3-MEDIUM', '4-NOT SPECIFIED', '5-LOW')
            [UNIFORM(0, 4, RANDOM())]::VARCHAR                    AS O_ORDERPRIORITY,
        'Clerk#' || LPAD(UNIFORM(1, 1000, RANDOM())::VARCHAR, 9, '0') AS O_CLERK,
        UNIFORM(1, 7, RANDOM())                                   AS NUM_LINES
    FROM (
        SELECT ROW_NUMBER() OVER (ORDER BY SEQ4()) AS rn
        FROM TABLE(GENERATOR(ROWCOUNT => 100000))
    )
    WHERE rn <= :N_ORDERS;

    -- 2. Line items: random values materialised first so they are stable
    CREATE OR REPLACE TEMPORARY TABLE _GEN_LINES_BASE AS
    SELECT
        o.O_ORDERKEY                                AS L_ORDERKEY,
        o.O_ORDERDATE,
        g.LN                                        AS L_LINENUMBER,
        UNIFORM(1, 200000, RANDOM())                AS L_PARTKEY,
        UNIFORM(1, 10000, RANDOM())                 AS L_SUPPKEY,
        UNIFORM(1, 50, RANDOM())                    AS L_QUANTITY,
        UNIFORM(0, 10, RANDOM()) / 100              AS L_DISCOUNT,
        UNIFORM(0, 8, RANDOM()) / 100               AS L_TAX,
        UNIFORM(1, 30, RANDOM())                    AS SHIP_DAYS,
        UNIFORM(30, 60, RANDOM())                   AS COMMIT_DAYS,
        UNIFORM(1, 30, RANDOM())                    AS TRANSIT_DAYS,
        ARRAY_CONSTRUCT('DELIVER IN PERSON', 'COLLECT COD', 'NONE', 'TAKE BACK RETURN')
            [UNIFORM(0, 3, RANDOM())]::VARCHAR      AS L_SHIPINSTRUCT,
        ARRAY_CONSTRUCT('REG AIR', 'AIR', 'RAIL', 'SHIP', 'TRUCK', 'MAIL', 'FOB')
            [UNIFORM(0, 6, RANDOM())]::VARCHAR      AS L_SHIPMODE
    FROM _GEN_ORDERS o
    JOIN (
        SELECT ROW_NUMBER() OVER (ORDER BY SEQ4()) AS LN
        FROM TABLE(GENERATOR(ROWCOUNT => 7))
    ) g ON g.LN <= o.NUM_LINES;

    CREATE OR REPLACE TEMPORARY TABLE _GEN_LINES AS
    SELECT
        b.L_ORDERKEY, b.L_PARTKEY, b.L_SUPPKEY, b.L_LINENUMBER,
        b.L_QUANTITY::NUMBER(12, 2)                                 AS L_QUANTITY,
        ROUND(b.L_QUANTITY * p.P_RETAILPRICE, 2)::NUMBER(12, 2)     AS L_EXTENDEDPRICE,
        b.L_DISCOUNT::NUMBER(12, 2)                                 AS L_DISCOUNT,
        b.L_TAX::NUMBER(12, 2)                                      AS L_TAX,
        'N'                                                         AS L_RETURNFLAG,
        'O'                                                         AS L_LINESTATUS,
        DATEADD('day', b.SHIP_DAYS, b.O_ORDERDATE)                  AS L_SHIPDATE,
        DATEADD('day', b.COMMIT_DAYS, b.O_ORDERDATE)                AS L_COMMITDATE,
        DATEADD('day', b.SHIP_DAYS + b.TRANSIT_DAYS, b.O_ORDERDATE) AS L_RECEIPTDATE,
        b.L_SHIPINSTRUCT, b.L_SHIPMODE
    FROM _GEN_LINES_BASE b
    JOIN SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.PART p ON p.P_PARTKEY = b.L_PARTKEY;

    -- 3. Final order headers with totals that reconcile to their lines
    CREATE OR REPLACE TEMPORARY TABLE _GEN_ORDERS_FINAL AS
    SELECT
        o.O_ORDERKEY, o.O_CUSTKEY,
        'O'                                                                     AS O_ORDERSTATUS,
        ROUND(SUM(l.L_EXTENDEDPRICE * (1 - l.L_DISCOUNT) * (1 + l.L_TAX)), 2)::NUMBER(12, 2) AS O_TOTALPRICE,
        o.O_ORDERDATE, o.O_ORDERPRIORITY, o.O_CLERK,
        0                                                                       AS O_SHIPPRIORITY
    FROM _GEN_ORDERS o
    JOIN _GEN_LINES l ON l.L_ORDERKEY = o.O_ORDERKEY
    GROUP BY o.O_ORDERKEY, o.O_CUSTKEY, o.O_ORDERDATE, o.O_ORDERPRIORITY, o.O_CLERK;

    -- 4. Customer attribute changes (~10% of order volume) -> drives the SCD2 snapshot
    CREATE OR REPLACE TEMPORARY TABLE _GEN_CUSTOMER_UPDATES AS
    SELECT C_CUSTKEY, C_ACCTBAL, C_MKTSEGMENT, UPDATED_AT
    FROM (
        SELECT
            UNIFORM(1, 150000, RANDOM())                                    AS C_CUSTKEY,
            ROUND(UNIFORM(-999.99::FLOAT, 9999.99::FLOAT, RANDOM()), 2)::NUMBER(12, 2) AS C_ACCTBAL,
            ARRAY_CONSTRUCT('AUTOMOBILE', 'BUILDING', 'FURNITURE', 'HOUSEHOLD', 'MACHINERY')
                [UNIFORM(0, 4, RANDOM())]::VARCHAR                          AS C_MKTSEGMENT,
            SYSDATE()                                                       AS UPDATED_AT,
            ROW_NUMBER() OVER (ORDER BY SEQ4())                             AS rn
        FROM TABLE(GENERATOR(ROWCOUNT => 100000))
    )
    WHERE rn <= GREATEST(1, FLOOR(:N_ORDERS / 10))
    QUALIFY ROW_NUMBER() OVER (PARTITION BY C_CUSTKEY ORDER BY rn) = 1;

    -- 5. "Send" the files: unload each dataset to the landing stage
    stmt := 'COPY INTO @ANALYTICS.RAW.LANDING/orders/batch_' || batch ||
            '_ FROM (SELECT * FROM _GEN_ORDERS_FINAL) FILE_FORMAT = (TYPE = PARQUET) HEADER = TRUE';
    EXECUTE IMMEDIATE :stmt;
    stmt := 'COPY INTO @ANALYTICS.RAW.LANDING/lineitems/batch_' || batch ||
            '_ FROM (SELECT * FROM _GEN_LINES) FILE_FORMAT = (TYPE = PARQUET) HEADER = TRUE';
    EXECUTE IMMEDIATE :stmt;
    stmt := 'COPY INTO @ANALYTICS.RAW.LANDING/customer_updates/batch_' || batch ||
            '_ FROM (SELECT * FROM _GEN_CUSTOMER_UPDATES) FILE_FORMAT = (TYPE = PARQUET) HEADER = TRUE';
    EXECUTE IMMEDIATE :stmt;

    SELECT COUNT(*) INTO :n_lines FROM _GEN_LINES;
    SELECT COUNT(*) INTO :n_updates FROM _GEN_CUSTOMER_UPDATES;

    DROP TABLE IF EXISTS _GEN_ORDERS;
    DROP TABLE IF EXISTS _GEN_LINES_BASE;
    DROP TABLE IF EXISTS _GEN_LINES;
    DROP TABLE IF EXISTS _GEN_ORDERS_FINAL;
    DROP TABLE IF EXISTS _GEN_CUSTOMER_UPDATES;

    RETURN 'batch ' || batch || ': ' || :N_ORDERS || ' orders, ' || n_lines ||
           ' lines, ' || n_updates || ' customer updates';
END;
$$;

-- ---------- Ingestion: stage -> raw tables (idempotent) ----------
CREATE OR REPLACE PROCEDURE LOAD_RAW()
RETURNS STRING
LANGUAGE SQL
EXECUTE AS CALLER
AS
$$
DECLARE
    before_cnt NUMBER;
    after_cnt  NUMBER;
BEGIN
    SELECT COUNT(*) INTO :before_cnt FROM ANALYTICS.RAW.ORDERS;

    COPY INTO ANALYTICS.RAW.ORDERS FROM (
        SELECT
            $1:O_ORDERKEY::NUMBER, $1:O_CUSTKEY::NUMBER, $1:O_ORDERSTATUS::VARCHAR,
            $1:O_TOTALPRICE::NUMBER(12, 2), $1:O_ORDERDATE::DATE, $1:O_ORDERPRIORITY::VARCHAR,
            $1:O_CLERK::VARCHAR, $1:O_SHIPPRIORITY::NUMBER,
            METADATA$FILENAME, SYSDATE()
        FROM @ANALYTICS.RAW.LANDING/orders/
    )
    FILE_FORMAT = (TYPE = PARQUET);

    COPY INTO ANALYTICS.RAW.LINEITEMS FROM (
        SELECT
            $1:L_ORDERKEY::NUMBER, $1:L_PARTKEY::NUMBER, $1:L_SUPPKEY::NUMBER, $1:L_LINENUMBER::NUMBER,
            $1:L_QUANTITY::NUMBER(12, 2), $1:L_EXTENDEDPRICE::NUMBER(12, 2),
            $1:L_DISCOUNT::NUMBER(12, 2), $1:L_TAX::NUMBER(12, 2),
            $1:L_RETURNFLAG::VARCHAR, $1:L_LINESTATUS::VARCHAR,
            $1:L_SHIPDATE::DATE, $1:L_COMMITDATE::DATE, $1:L_RECEIPTDATE::DATE,
            $1:L_SHIPINSTRUCT::VARCHAR, $1:L_SHIPMODE::VARCHAR,
            METADATA$FILENAME, SYSDATE()
        FROM @ANALYTICS.RAW.LANDING/lineitems/
    )
    FILE_FORMAT = (TYPE = PARQUET);

    COPY INTO ANALYTICS.RAW.CUSTOMER_UPDATES FROM (
        SELECT
            $1:C_CUSTKEY::NUMBER, $1:C_ACCTBAL::NUMBER(12, 2), $1:C_MKTSEGMENT::VARCHAR,
            $1:UPDATED_AT::TIMESTAMP_NTZ,
            METADATA$FILENAME, SYSDATE()
        FROM @ANALYTICS.RAW.LANDING/customer_updates/
    )
    FILE_FORMAT = (TYPE = PARQUET);

    SELECT COUNT(*) INTO :after_cnt FROM ANALYTICS.RAW.ORDERS;
    RETURN 'loaded ' || (after_cnt - before_cnt) || ' new orders';
END;
$$;
