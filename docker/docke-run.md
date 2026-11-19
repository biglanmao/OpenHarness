docker pull debian:bookworm

docker build --pull=false -t bookworm:ohmo .

docker run -itd \
  --name openhanress \
  --network host \
  -v /Users/username/project/curr_project:/root/project \
  -v /Users/username/Library/docker/debian_data/.agents:/root/.agents \
  -v /Users/username/Library/docker/debian_data/.claude:/root/.claude \
  -v /Users/username/Library/docker/debian_data/.ohmo:/root/.ohmo \
  -v /Users/username/Library/docker/debian_data/.openharness:/root/.openharness \
  debian:bookworm-ohmo
