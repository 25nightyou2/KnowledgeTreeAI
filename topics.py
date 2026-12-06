"""Canonical topic rules. All custom expressions are literal keywords."""
from legacy_import import TOPICS as PROTOTYPE_RULES

RULES = {}
for path, terms in PROTOTYPE_RULES.items():
    if path.startswith('Cloud/'):
        path = path.removeprefix('Cloud/')
    elif path.startswith('Database/'):
        path = 'Backend/' + path
    elif path.startswith('System Design/'):
        path = 'Software Engineer/' + path
    elif path.startswith('Algorithms/'):
        path = 'LeetCode/Algorithms/Practice'
    RULES[path] = terms

RULES.update({
    'Azure/Storage/Services': ['azure storage', 'azure blob', 'azure files', 'azure table', 'storage account', 'az-900'],
    'AWS/Compute/Services': ['aws lambda', 'amazon ec2', 'ec2', 'aws ecs', 'fargate', 'eks'],
    'AWS/Storage/Services': ['amazon s3', 's3 bucket', 'amazon ebs', 'amazon efs', 'glacier'],
    'AWS/Integration/Messaging': ['amazon sqs', 'aws sqs', 'amazon sns', 'eventbridge', 'sqs queue'],
    'AWS/Platform/Fundamentals': ['amazon web services', 'aws', 'cloudwatch', 'cloudformation', 'dynamodb'],
    'FullStack/Integration/API and UI': ['full stack', 'fullstack', '全栈', '前后端集成', 'api integration', 'server-side pagination', 'shipment manager'],
    'Frontend/Angular/Fundamentals': ['angular', 'standalone component', 'angular component'],
    'Frontend/Web/Browser and UI': ['frontend', 'front end', '前端', 'dom', 'typescript', 'javascript', 'css grid', 'flexbox', 'accessibility'],
    'Backend/Development/Fundamentals': ['backend', 'back end', '后端', 'c#', '.net', 'sql server', 'sql', 'dependency injection'],
    '面试准备/技术面试/练习': ['面试准备', '面试题', '模拟面试', '技术面试', 'technical interview', 'interview prep', 'mock interview', 'interview question'],
    '面试准备/行为面试/回答结构': ['behavioral interview', 'star method', '行为面试', '面试回答', 'project experience'],
    'LeetCode/Data Structures/Practice': ['hash map', 'linked list', 'monotonic stack', 'bfs', 'dfs', 'leetcode', '力扣'],
    'Software Engineer/Engineering/Practices': ['software engineer', '软件工程', 'system design', '系统设计', 'unit test', 'integration test', 'test driven development', 'git merge', 'code review'],
})
# Broad words can qualify their own branch, but never override a more specific leaf.
RULES['Azure/Cloud Fundamentals'].append('azure')
ROOTS = ['Azure', 'AWS', 'FullStack', 'Frontend', 'Backend', '面试准备', 'LeetCode', 'Software Engineer']
