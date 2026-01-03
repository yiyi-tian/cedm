from flask import Flask, jsonify
from flask_jwt_extended import JWTManager
from database import init_database
from auth import login, require_role
from ecu import create_ecu, get_ecus, get_ecu, update_ecu_status, delete_ecu, get_ecu_logs
from ecugroup import (
    create_ecu_group, get_ecu_groups, get_ecu_group, 
    update_ecu_group, delete_ecu_group, add_ecu_to_group,
    remove_ecu_from_group, get_group_ecus
)
import os
from dotenv import load_dotenv

# 加载环境变量
load_dotenv()

app = Flask(__name__)

# 配置
app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv('SQLALCHEMY_DATABASE_URI', 'sqlite:///cloud_edge_ecu.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['JWT_SECRET_KEY'] = os.getenv('JWT_SECRET_KEY', 'default-secret-key')  # 从环境变量获取JWT密钥
app.config['JWT_ALGORITHM'] = 'HS256'  # 指定JWT算法
app.config['JWT_ACCESS_TOKEN_EXPIRES'] = 900  # 设置令牌过期时间为15分钟

# 初始化扩展
jwt = JWTManager(app)

# 初始化数据库
init_database(app)

# 认证相关路由
@app.route('/api/auth/login', methods=['POST'])
def api_login():
    return login()

# ECU管理路由
@app.route('/api/ecus', methods=['GET'])
@require_role(['admin', 'operator'])
def api_get_ecus():
    return get_ecus()

@app.route('/api/ecus/<ecu_id>', methods=['GET'])
@require_role(['admin', 'operator'])
def api_get_ecu(ecu_id):
    return get_ecu(ecu_id)

@app.route('/api/ecus', methods=['POST'])
@require_role(['admin'])
def api_create_ecu():
    return create_ecu()

@app.route('/api/ecus/<ecu_id>/status', methods=['PUT'])
@require_role(['admin', 'operator'])
def api_update_ecu_status(ecu_id):
    return update_ecu_status(ecu_id)

@app.route('/api/ecus/<ecu_id>', methods=['DELETE'])
@require_role(['admin'])
def api_delete_ecu(ecu_id):
    return delete_ecu(ecu_id)

@app.route('/api/ecus/logs', methods=['GET'])
@require_role(['admin', 'operator'])
def api_get_ecu_logs():
    return get_ecu_logs()

# ECU组管理路由
@app.route('/api/ecu-groups', methods=['GET'])
@require_role(['admin', 'operator'])
def api_get_ecu_groups():
    return get_ecu_groups()

@app.route('/api/ecu-groups', methods=['POST'])
@require_role(['admin'])
def api_create_ecu_group():
    return create_ecu_group()

@app.route('/api/ecu-groups/<int:group_id>', methods=['GET'])
@require_role(['admin', 'operator'])
def api_get_ecu_group(group_id):
    return get_ecu_group(group_id)

@app.route('/api/ecu-groups/<int:group_id>', methods=['PUT'])
@require_role(['admin'])
def api_update_ecu_group(group_id):
    return update_ecu_group(group_id)

@app.route('/api/ecu-groups/<int:group_id>', methods=['DELETE'])
@require_role(['admin'])
def api_delete_ecu_group(group_id):
    return delete_ecu_group(group_id)

@app.route('/api/ecu-groups/<int:group_id>/ecus', methods=['POST'])
@require_role(['admin'])
def api_add_ecu_to_group(group_id):
    return add_ecu_to_group(group_id)

@app.route('/api/ecu-groups/<int:group_id>/ecus', methods=['DELETE'])
@require_role(['admin'])
def api_remove_ecu_from_group(group_id):
    return remove_ecu_from_group(group_id)

@app.route('/api/ecu-groups/<int:group_id>/ecus', methods=['GET'])
@require_role(['admin', 'operator'])
def api_get_group_ecus(group_id):
    return get_group_ecus(group_id)

# 错误处理
@app.errorhandler(404)
def not_found(error):
    return jsonify({'message': '资源未找到'}), 404

@app.errorhandler(500)
def internal_server_error(error):
    return jsonify({'message': '服务器内部错误'}), 500

# JWT错误处理
@jwt.unauthorized_loader
def unauthorized_callback(callback):
    return jsonify({'message': '未提供认证令牌'}), 401

@jwt.invalid_token_loader
def invalid_token_callback(callback):
    return jsonify({'message': '无效的认证令牌'}), 401

@jwt.expired_token_loader
def expired_token_callback(callback):
    return jsonify({'message': '认证令牌已过期'}), 401

if __name__ == '__main__':
    # 使用环境变量配置端口，默认8080
    port = int(os.getenv('PORT', 8080))
    # 生产环境应关闭debug模式
    debug = os.getenv('FLASK_DEBUG', 'True').lower() == 'true'
    app.run(debug=debug, port=port)