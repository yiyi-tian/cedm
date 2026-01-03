from datetime import datetime
from flask import request, jsonify
import uuid
from models import db, ECU, ECULog

def create_ecu():
    """创建ECU"""
    data = request.get_json()
    
    # 验证请求数据
    required_fields = ['name', 'model', 'firmware_ver', 'edge_node_id']
    for field in required_fields:
        if field not in data:
            return jsonify({'message': f'{field}是必填项'}), 400
    
    # 生成ECU ID
    ecu_id = str(uuid.uuid4())
    
    # 创建ECU记录
    ecu = ECU(
        id=ecu_id,
        name=data['name'],
        model=data['model'],
        firmware_ver=data['firmware_ver'],
        status=data.get('status', 'offline'),
        edge_node_id=data['edge_node_id'],
        last_seen=datetime.utcnow(),
        created_at=datetime.utcnow()
    )
    
    try:
        db.session.add(ecu)
        db.session.commit()
        
        # 记录日志
        log_ecu_action(ecu_id, 'register', f'ECU {data["name"]} 已注册')
        
        return jsonify({
            'id': ecu.id,
            'name': ecu.name,
            'model': ecu.model,
            'firmware_ver': ecu.firmware_ver,
            'status': ecu.status,
            'edge_node_id': ecu.edge_node_id,
            'last_seen': ecu.last_seen.isoformat(),
            'created_at': ecu.created_at.isoformat()
        }), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'message': f'创建ECU失败: {str(e)}'}), 500

def get_ecus():
    """获取所有ECU"""
    ecus = ECU.query.all()
    
    result = []
    for ecu in ecus:
        result.append({
            'id': ecu.id,
            'name': ecu.name,
            'model': ecu.model,
            'firmware_ver': ecu.firmware_ver,
            'status': ecu.status,
            'edge_node_id': ecu.edge_node_id,
            'last_seen': ecu.last_seen.isoformat(),
            'created_at': ecu.created_at.isoformat()
        })
    
    return jsonify(result), 200

def get_ecu(ecu_id):
    """获取特定ECU"""
    ecu = ECU.query.get(ecu_id)
    
    if not ecu:
        return jsonify({'message': 'ECU不存在'}), 404
    
    return jsonify({
        'id': ecu.id,
        'name': ecu.name,
        'model': ecu.model,
        'firmware_ver': ecu.firmware_ver,
        'status': ecu.status,
        'edge_node_id': ecu.edge_node_id,
        'last_seen': ecu.last_seen.isoformat(),
        'created_at': ecu.created_at.isoformat()
    }), 200

def update_ecu_status(ecu_id):
    """更新ECU状态"""
    data = request.get_json()
    
    if 'status' not in data:
        return jsonify({'message': 'status是必填项'}), 400
    
    ecu = ECU.query.get(ecu_id)
    
    if not ecu:
        return jsonify({'message': 'ECU不存在'}), 404
    
    # 更新状态和最后在线时间
    old_status = ecu.status
    ecu.status = data['status']
    ecu.last_seen = datetime.utcnow()
    
    try:
        db.session.commit()
        
        # 记录日志
        log_ecu_action(ecu_id, 'update_status', f'状态从 {old_status} 更改为 {data["status"]}')
        
        return jsonify({
            'id': ecu.id,
            'name': ecu.name,
            'model': ecu.model,
            'firmware_ver': ecu.firmware_ver,
            'status': ecu.status,
            'edge_node_id': ecu.edge_node_id,
            'last_seen': ecu.last_seen.isoformat(),
            'created_at': ecu.created_at.isoformat()
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'message': f'更新ECU状态失败: {str(e)}'}), 500

def delete_ecu(ecu_id):
    """删除ECU"""
    ecu = ECU.query.get(ecu_id)
    
    if not ecu:
        return jsonify({'message': 'ECU不存在'}), 404
    
    try:
        db.session.delete(ecu)
        db.session.commit()
        
        # 记录日志
        log_ecu_action(ecu_id, 'delete', 'ECU已删除')
        
        return jsonify({'message': 'ECU已删除'}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'message': f'删除ECU失败: {str(e)}'}), 500

def get_ecu_logs():
    """获取ECU日志"""
    ecu_id = request.args.get('ecu_id')
    
    if ecu_id:
        logs = ECULog.query.filter_by(ecu_id=ecu_id).order_by(ECULog.timestamp.desc()).all()
    else:
        logs = ECULog.query.order_by(ECULog.timestamp.desc()).all()
    
    result = []
    for log in logs:
        result.append({
            'id': log.id,
            'ecu_id': log.ecu_id,
            'action': log.action,
            'details': log.details,
            'timestamp': log.timestamp.isoformat()
        })
    
    return jsonify(result), 200

def log_ecu_action(ecu_id, action, details):
    """记录ECU操作日志"""
    log = ECULog(
        ecu_id=ecu_id,
        action=action,
        details=details
    )
    
    try:
        db.session.add(log)
        db.session.commit()
    except Exception as e:
        print(f'记录ECU日志失败: {str(e)}')
        db.session.rollback()