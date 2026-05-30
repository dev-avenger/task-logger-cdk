from pathlib import Path

from constructs import Construct
from aws_cdk import (
    aws_ec2 as ec2,
    aws_rds as rds,
    aws_lambda as _lambda,
    SecretValue,
    Duration,
    RemovalPolicy,
    CfnOutput,
    Stack,
    
)

import aws_cdk.aws_lambda_python_alpha as lambda_python_alpha

class TaskLoggerCdkStack(Stack):
    def __init__(self, scope: Construct, id: str, **kwargs) -> None:
        super().__init__(scope, id, **kwargs)

        # Create a new VPC
        vpc = ec2.Vpc(
            self,
            "TaskLoggerVpc",
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="public-subnet",
                    subnet_type=ec2.SubnetType.PUBLIC,
                    cidr_mask=24,
                ),
                ec2.SubnetConfiguration(
                    name="isolated-subnet",
                    subnet_type=ec2.SubnetType.PRIVATE_ISOLATED,
                    cidr_mask=28,
                ),
            ],
        )

        # Open port 80 and 22 in the security group
        security_group = ec2.SecurityGroup(
            self,
            "TaskLoggerSecurityGroup",
            vpc=vpc,
            allow_all_outbound=True,
        )
        security_group.add_ingress_rule(ec2.Peer.any_ipv4(), ec2.Port.tcp(80), "HTTP")
        security_group.add_ingress_rule(ec2.Peer.any_ipv4(), ec2.Port.tcp(22), "SSH")

        # Create a new key pair
        key_name = "TaskLoggerKeyPair"
        key_pair = ec2.CfnKeyPair(
            self,
            "MyKeyPair",
            key_name=key_name,
            public_key_material=Path(__file__).parent.joinpath('public_key').read_text()
        )

        # Add user data to install required software
        user_data_script_content = Path(__file__).parent.joinpath('user-data.sh').read_text()
        user_data = ec2.UserData.custom(user_data_script_content)

        # Create an EC2 instance, here we use CfnInstance to preserve the IP
        instance = ec2.Instance(
            self,
            "TaskLoggerInstance",
            instance_type=ec2.InstanceType("t2.micro"),
            machine_image=ec2.MachineImage.latest_amazon_linux2023(),
            vpc=vpc,
            security_group=security_group,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            key_name=key_name,
            user_data_causes_replacement=True,
            user_data=user_data,
        )

        # Create a static IP:
        eip = ec2.CfnEIP(self, 'TaskLoggerInstanceIP')
        ec2.CfnEIPAssociation(self, "ElasticIpAssociation", eip=eip.ref, instance_id=instance.instance_id)

        # Allow SSH access to the instance
        instance.connections.allow_from_any_ipv4(ec2.Port.tcp(22), "SSH access")

        # Output the public IP address of the instance
        CfnOutput(
            self,
            "TaskLoggerInstancePublicIp",
            value=instance.instance_public_ip,
            description="Public IP address of the EC2 instance",
        )
        # Output the public IP address of the instance
        CfnOutput(
            self,
            "TaskLoggerInstanceId",
            value=instance.instance_id,
            description="ID of the EC2 instance",
        )
        
         # Create an Aurora cluster:
        db_instance = rds.DatabaseCluster(
            self,
            "TaskLoggerAuroraDb",
            vpc=vpc,
            vpc_subnets=ec2.SubnetSelection(
                subnet_type=ec2.SubnetType.PRIVATE_ISOLATED
            ),
            engine=rds.DatabaseClusterEngine.aurora_mysql(
                version=rds.AuroraMysqlEngineVersion.VER_3_04_0
            ),
            default_database_name="task_logger",
            credentials=rds.Credentials.from_username(
                "root", password=SecretValue.unsafe_plain_text("password")
            ),
            backup=rds.BackupProps(retention=Duration.days(1)),
            deletion_protection=False,
            removal_policy=RemovalPolicy.DESTROY,
            writer=rds.ClusterInstance.serverless_v2(
                "writer",
                publicly_accessible=False,
            ),
            readers=[
                rds.ClusterInstance.serverless_v2("reader1"),
            ],
            serverless_v2_max_capacity=2,
        )

        db_instance.connections.allow_from(instance, ec2.Port.tcp(3306))

        # Output the database endpoint address
        CfnOutput(
            self,
            "TaskLoggerDbEndpointAddress",
            value=db_instance.cluster_endpoint.hostname,
            description="Database endpoint address",
        )
        
                # Add an AWS Lambda
        task_logger_lambda = lambda_python_alpha.PythonFunction(
            self,
            "TaskLoggerLambda",
            runtime=_lambda.Runtime.PYTHON_3_10,
            architecture=_lambda.Architecture.X86_64,
            entry="./task_logger_cdk/lambda",
            index="task_logger.py",
            handler="lambda_handler",
            vpc=vpc,
            environment={
                "DB_HOST": db_instance.cluster_endpoint.hostname,
                "DB_USER": "root",
                "DB_PSWD": "password",
                "DB_NAME": "task_logger",
            },
            timeout=Duration.seconds(30),
        )

        # Create a Function URL for the AWS Lambda and can be invoked by everyone
        function_url = task_logger_lambda.add_function_url(
            auth_type=_lambda.FunctionUrlAuthType.NONE
        )

        # Print out the Function URL
        CfnOutput(
            self,
            "TaskLoggerLambdaFunctionUrl",
            value=function_url.url,
            description="Function URL for the AWS Lambda",
        )

        # Grant read/access to the RDS instance
        db_instance.connections.allow_from(task_logger_lambda, ec2.Port.tcp(3306))