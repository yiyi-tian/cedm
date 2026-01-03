from flask import request, jsonify
from flask_jwt_extended import create_access_token, jwt_required, get_jwt_identity, verify_jwt_in_request, get_jwt
from passlib.hash import pbkdf2_sha256
from models import db, User

def login():
    """用户登录"""
    data = request.get_json()
    
    # 验证请求数据
    if not data or not 'username' in data or not 'password' in data:
        return jsonify({'message': '用户名和密码是必填项'}), 400
    
    username = data['username']
    password = data['password']
    
    # 查找用户
    user = User.query.filter_by(username=username).first()
    
    # 验证用户和密码
    if not user or not pbkdf2_sha256.verify(password, user.password):
        return jsonify({'message': '无效的用户名或密码'}), 401
    
    # 创建JWT令牌 - 使用用户ID作为subject（字符串），并将其他信息放在claims中
    access_token = create_access_token(
        identity=str(user.id),  # 使用字符串作为subject
        additional_claims={
            'username': user.username,
            'role': user.role
        }
    )
    
    return jsonify({
        'token': access_token,
        'user': {
            'id': user.id,
            'username': user.username,
            'role': user.role,
            'created_at': user.created_at.isoformat()
        }
    }), 200

from functools import wraps

def require_role(allowed_roles):
    """角色验证装饰器"""
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            try:
                # 手动验证JWT令牌
                verify_jwt_in_request()
            except Exception as e:
                return jsonify({'message': f'无效的认证令牌: {str(e)}'}), 401
            
            # 获取JWT声明
            jwt = get_jwt()
            user_role = jwt.get('role')
            
            if not user_role:
                return jsonify({'message': '无效的用户角色'}), 401
                
            if user_role not in allowed_roles:
                return jsonify({'message': '权限不足'}), 403
            
            return func(*args, **kwargs)
        return wrapper
    return decorator