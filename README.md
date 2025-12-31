# 📚 Ima.Copilot API

## Install / 安装

### 🐳 Docker compose
```shell
mkdir /opt/ima2api
cd /opt/ima2api
wget https://raw.githubusercontent.com/aahl/ima2api/refs/heads/main/docker-compose.yml
docker compose up -d
```

### 🐳 Docker run
```shell
docker run -d \
  --name ima2api \
  --restart=unless-stopped \
  -p 8821:80 \
  ghcr.nju.edu.cn/aahl/ima2api:main
```


## 💻 Usage / 使用

```shell
curl -X POST "http://0.0.0.0:8821/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "ima",
    "messages": [
      {"role": "user", "content": "hi"}
    ],
    "knowledge_ids": ["7700000000000000"],
    "stream": true
  }'
```
