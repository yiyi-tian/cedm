-- MySQL 8.0.16+ | 新库初始化，不迁移已有表结构
-- 逻辑外键由服务层在事务内校验。分组移动需防环，删除分组前检查子组和成员。
-- 删除设备时同步解除有效分组关系并写入事件，保留历史指令和事件。
SET NAMES utf8mb4;
CREATE DATABASE IF NOT EXISTS db_device_manager
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE db_device_manager;

CREATE TABLE IF NOT EXISTS tbl_device (
  id BIGINT UNSIGNED NOT NULL COMMENT '雪花ID，由应用层生成并显式传入',
  code VARCHAR(64) COLLATE utf8mb4_0900_as_cs NOT NULL COMMENT '设备编码，区分大小写，应用层禁止修改，逻辑删除后不可复用',
  name VARCHAR(100) NOT NULL,
  type VARCHAR(50) NOT NULL,
  secret_hash VARCHAR(255) NOT NULL COMMENT '设备密钥哈希',
  is_enabled TINYINT UNSIGNED NOT NULL DEFAULT 1,
  is_online TINYINT UNSIGNED NOT NULL DEFAULT 0,
  last_heartbeat_at DATETIME DEFAULT NULL,
  status_data JSON DEFAULT NULL COMMENT '最近一次上报的状态',
  description VARCHAR(255) DEFAULT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  is_deleted TINYINT UNSIGNED NOT NULL DEFAULT 0,
  deleted_at DATETIME DEFAULT NULL,
  CHECK ((is_deleted = 0 AND deleted_at IS NULL) OR (is_deleted = 1 AND deleted_at IS NOT NULL)),
  CHECK (is_enabled IN (0,1) AND is_online IN (0,1)),
  -- 逻辑删除设备时需在同一条 UPDATE 中设置 is_deleted=1、deleted_at=CURRENT_TIMESTAMP、is_enabled=0、is_online=0。
  CHECK (is_online <= is_enabled AND is_enabled + is_deleted <= 1),
  UNIQUE KEY uk_code (code),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备';

CREATE TABLE IF NOT EXISTS tbl_group (
  id BIGINT UNSIGNED NOT NULL COMMENT '雪花ID，由应用层生成并显式传入',
  name VARCHAR(100) NOT NULL,
  type VARCHAR(50) NOT NULL,
  parent_id BIGINT UNSIGNED DEFAULT NULL COMMENT '逻辑关联 tbl_group.id，NULL 表示根分组',
  description VARCHAR(255) DEFAULT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  is_deleted TINYINT UNSIGNED NOT NULL DEFAULT 0,
  deleted_at DATETIME DEFAULT NULL,
  CHECK ((is_deleted = 0 AND deleted_at IS NULL) OR (is_deleted = 1 AND deleted_at IS NOT NULL)),
  -- 根分组单独标识，避免与实际 ID 为 0 的父分组冲突。已删除记录不参与名称唯一性检查。
  UNIQUE KEY uk_parent_id_name (
    (parent_id IS NULL),
    (IFNULL(parent_id, 0)),
    (IF(is_deleted = 0, name, NULL))
  ),
  KEY idx_parent_id (parent_id),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备分组';

CREATE TABLE IF NOT EXISTS tbl_device_and_group (
  id BIGINT UNSIGNED NOT NULL COMMENT '雪花ID，由应用层生成并显式传入',
  device_id BIGINT UNSIGNED NOT NULL COMMENT '逻辑关联 tbl_device.id',
  group_id BIGINT UNSIGNED NOT NULL COMMENT '逻辑关联 tbl_group.id',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  is_deleted TINYINT UNSIGNED NOT NULL DEFAULT 0,
  deleted_at DATETIME DEFAULT NULL,
  CHECK ((is_deleted = 0 AND deleted_at IS NULL) OR (is_deleted = 1 AND deleted_at IS NOT NULL)),
  -- 重新加入时恢复原记录，清空 deleted_at，历次变更另记入事件表
  UNIQUE KEY uk_device_id_group_id (device_id, group_id),
  KEY idx_group_id (group_id),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备与分组的多对多关系';

CREATE TABLE IF NOT EXISTS tbl_command (
  id BIGINT UNSIGNED NOT NULL COMMENT '雪花ID，由应用层生成并显式传入',
  device_id BIGINT UNSIGNED NOT NULL COMMENT '逻辑关联 tbl_device.id',
  type VARCHAR(64) NOT NULL,
  params JSON DEFAULT NULL,
  status TINYINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '0待发送 1已发送 2成功 3失败 4超时 5已取消',
  result JSON DEFAULT NULL,
  sent_at DATETIME DEFAULT NULL,
  completed_at DATETIME DEFAULT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  CHECK (status BETWEEN 0 AND 5),
  KEY idx_device_id_created_at (device_id, created_at),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='指令记录';

CREATE TABLE IF NOT EXISTS tbl_event (
  id BIGINT UNSIGNED NOT NULL COMMENT '雪花ID，由应用层生成并显式传入',
  device_id BIGINT UNSIGNED NOT NULL COMMENT '逻辑关联 tbl_device.id',
  type VARCHAR(64) NOT NULL COMMENT '如 REGISTER、UPDATE、DELETE、GROUP_JOIN、GROUP_LEAVE',
  data JSON DEFAULT NULL COMMENT '事件详情或变更前后快照，不记录密钥',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_device_id_created_at (device_id, created_at),
  PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备事件记录';
