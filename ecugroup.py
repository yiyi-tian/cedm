from datetime import datetime
from flask import request, jsonify
from models import db, ECUGroup, ECU

def create_ecu_group():
    """创建ECU组"""
    data = request.get_json()
    
    # 验证请求数据
    if 'name' not in data:
        return jsonify({'message': '组名称是必填项'}), 400
    
    # 检查组名是否已存在
    existing_group = ECUGroup.query.filter_by(name=data['name']).first()
    if existing_group:
        return jsonify({'message': '组名称已存在'}), 409
    
    # 创建ECU组
    ecu_group = ECUGroup(
        name=data['name'],
        description=data.get('description', '')
    )
    
    try:
        db.session.add(ecu_group)
        db.session.commit()
        
        return jsonify({
            'id': ecu_group.id,
            'name': ecu_group.name,
            'description': ecu_group.description,
            'created_at': ecu_group.created_at.isoformat(),
            'updated_at': ecu_group.updated_at.isoformat(),
            'ecu_count': 0
        }), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'message': f'创建ECU组失败: {str(e)}'}), 500

def get_ecu_groups():
    """获取所有ECU组"""
    groups = ECUGroup.query.all()
    
    result = []
    for group in groups:
        result.append({
            'id': group.id,
            'name': group.name,
            'description': group.description,
            'created_at': group.created_at.isoformat(),
            'updated_at': group.updated_at.isoformat(),
            'ecu_count': len(group.ecus)
        })
    
    return jsonify(result), 200

def get_ecu_group(group_id):
    """获取特定ECU组"""
    group = ECUGroup.query.get(group_id)
    
    if not group:
        return jsonify({'message': 'ECU组不存在'}), 404
    
    # 获取组内的ECU列表
    ecus = []
    for ecu in group.ecus:
        ecus.append({
            'id': ecu.id,
            'name': ecu.name,
            'model': ecu.model,
            'status': ecu.status
        })
    
    return jsonify({
        'id': group.id,
        'name': group.name,
        'description': group.description,
        'created_at': group.created_at.isoformat(),
        'updated_at': group.updated_at.isoformat(),
        'ecus': ecus
    }), 200

def update_ecu_group(group_id):
    """更新ECU组"""
    data = request.get_json()
    
    group = ECUGroup.query.get(group_id)
    
    if not group:
        return jsonify({'message': 'ECU组不存在'}), 404
    
    # 检查组名是否已被其他组使用
    if 'name' in data and data['name'] != group.name:
        existing_group = ECUGroup.query.filter_by(name=data['name']).first()
        if existing_group:
            return jsonify({'message': '组名称已存在'}), 409
    
    # 更新组信息
    if 'name' in data:
        group.name = data['name']
    if 'description' in data:
        group.description = data['description']
    
    try:
        db.session.commit()
        
        return jsonify({
            'id': group.id,
            'name': group.name,
            'description': group.description,
            'created_at': group.created_at.isoformat(),
            'updated_at': group.updated_at.isoformat(),
            'ecu_count': len(group.ecus)
        }), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'message': f'更新ECU组失败: {str(e)}'}), 500

def delete_ecu_group(group_id):
    """删除ECU组"""
    group = ECUGroup.query.get(group_id)
    
    if not group:
        return jsonify({'message': 'ECU组不存在'}), 404
    
    try:
        # 删除组（会自动解除与ECU的关联）
        db.session.delete(group)
        db.session.commit()
        
        return jsonify({'message': 'ECU组已删除'}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'message': f'删除ECU组失败: {str(e)}'}), 500

def add_ecu_to_group(group_id):
    """将ECU添加到组中"""
    data = request.get_json()
    
    # 验证请求数据
    if 'ecu_ids' not in data or not isinstance(data['ecu_ids'], list):
        return jsonify({'message': '请提供有效的ECU ID列表'}), 400
    
    group = ECUGroup.query.get(group_id)
    if not group:
        return jsonify({'message': 'ECU组不存在'}), 404
    
    added_count = 0
    not_found_ids = []
    
    for ecu_id in data['ecu_ids']:
        ecu = ECU.query.get(ecu_id)
        if ecu:
            if ecu not in group.ecus:
                group.ecus.append(ecu)
                added_count += 1
        else:
            not_found_ids.append(ecu_id)
    
    try:
        db.session.commit()
        
        result = {
            'message': f'成功添加 {added_count} 个ECU到组中',
            'added_count': added_count,
            'total_ecus_in_group': len(group.ecus)
        }
        
        if not_found_ids:
            result['not_found_ecu_ids'] = not_found_ids
        
        return jsonify(result), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'message': f'添加ECU到组失败: {str(e)}'}), 500

def remove_ecu_from_group(group_id):
    """从组中移除ECU"""
    data = request.get_json()
    
    # 验证请求数据
    if 'ecu_ids' not in data or not isinstance(data['ecu_ids'], list):
        return jsonify({'message': '请提供有效的ECU ID列表'}), 400
    
    group = ECUGroup.query.get(group_id)
    if not group:
        return jsonify({'message': 'ECU组不存在'}), 404
    
    removed_count = 0
    not_found_ids = []
    
    for ecu_id in data['ecu_ids']:
        ecu = ECU.query.get(ecu_id)
        if ecu:
            if ecu in group.ecus:
                group.ecus.remove(ecu)
                removed_count += 1
        else:
            not_found_ids.append(ecu_id)
    
    try:
        db.session.commit()
        
        result = {
            'message': f'成功从组中移除 {removed_count} 个ECU',
            'removed_count': removed_count,
            'total_ecus_in_group': len(group.ecus)
        }
        
        if not_found_ids:
            result['not_found_ecu_ids'] = not_found_ids
        
        return jsonify(result), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({'message': f'从组中移除ECU失败: {str(e)}'}), 500

def get_group_ecus(group_id):
    """获取组内所有ECU"""
    group = ECUGroup.query.get(group_id)
    
    if not group:
        return jsonify({'message': 'ECU组不存在'}), 404
    
    result = []
    for ecu in group.ecus:
        result.append({
            'id': ecu.id,
            'name': ecu.name,
            'model': ecu.model,
            'firmware_ver': ecu.firmware_ver,
            'status': ecu.status,
            'edge_node_id': ecu.edge_node_id,
            'last_seen': ecu.last_seen.isoformat()
        })
    
    return jsonify({
        'group_id': group.id,
        'group_name': group.name,
        'ecus': result,
        'total_count': len(result)
    }), 200
