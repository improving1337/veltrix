import aiohttp


async def chat(api_key, prompt, content, *, temperature, json_mode=False, max_tokens=None):
    payload = {
        'model': 'deepseek-chat',
        'temperature': temperature,
        'messages': [{'role': 'system', 'content': prompt}, {'role': 'user', 'content': content}],
    }
    if json_mode:
        payload['response_format'] = {'type': 'json_object'}
    if max_tokens is not None:
        payload['max_tokens'] = max_tokens
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        async with session.post('https://api.deepseek.com/chat/completions',
                                headers={'Authorization': 'Bearer ' + api_key}, json=payload) as response:
            if response.status >= 400:
                raise RuntimeError(f'DeepSeek HTTP {response.status}')
            body = await response.json(content_type=None)
    return body['choices'][0]['message']['content']
